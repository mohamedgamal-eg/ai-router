"""محرك التبديل: retry + حصص + circuit breaker + ذاكرة مشتركة."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Optional

from .breaker import Breaker
from .config import Settings
from .errors import AllProvidersFailed, ProviderError
from .providers import HttpTransport, Provider, Transport
from .quota import Quota
from .store import Store


@dataclass
class ChatResult:
    session_id: str
    reply: str
    provider: str
    model: str
    usage: dict[str, int] = field(default_factory=dict)
    fallbacks: list[dict[str, Any]] = field(default_factory=list)
    attempts: int = 0
    latency_ms: int = 0
    memory_messages: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "reply": self.reply,
            "provider": self.provider,
            "model": self.model,
            "usage": self.usage,
            "fallbacks": self.fallbacks,
            "attempts": self.attempts,
            "latency_ms": self.latency_ms,
            "memory_messages": self.memory_messages,
        }


class Router:
    def __init__(self, settings: Settings, store: Store, transport: Optional[Transport] = None,
                 now_fn: Optional[Callable[[], datetime]] = None,
                 sleep_fn: Optional[Callable[[float], None]] = None):
        self.settings = settings
        self.store = store
        self.transport = transport or HttpTransport()
        self._now = now_fn or (lambda: datetime.now(tz=settings.zone))
        self._sleep = sleep_fn or time.sleep
        self.quota = Quota(store, settings, self._now)
        self.breaker = Breaker(store, settings, self._now)
        self._latency: dict[str, int] = {}
        self._last_error: dict[str, str] = {}

    # ---------- أدوات ----------
    def _candidates(self, preferred: Optional[str]) -> list[str]:
        order = list(self.settings.order)
        if preferred:
            preferred = preferred.strip().lower()
            if preferred in self.settings.providers:
                order = [preferred] + [p for p in order if p != preferred]
        return order

    def _history(self, session_id: str) -> list[dict[str, Any]]:
        limit = max(2, self.settings.history_limit)
        rows = self.store.messages(session_id, limit=limit)
        # نبدأ دائمًا برسالة مستخدم حتى لا يرفض المزود سياقًا معلّقًا
        while rows and rows[0]["role"] != "user":
            rows.pop(0)
        return rows

    def _backoff(self, attempt: int, retry_after: Optional[float]) -> float:
        if retry_after and retry_after > 0:
            return min(retry_after, self.settings.retry_max_delay)
        delay = self.settings.retry_base_delay * (2 ** attempt)
        return min(delay, self.settings.retry_max_delay)

    # ---------- الطلب ----------
    def chat(self, message: str, session_id: Optional[str] = None,
             preferred_provider: Optional[str] = None,
             system_prompt: Optional[str] = None) -> ChatResult:
        message = (message or "").strip()
        if not message:
            raise ValueError("empty message")

        session = self.store.get_session(session_id) if session_id else None
        if session is None:
            session = self.store.create_session(session_id, title=message[:60])
        sid = session["id"]

        self.store.add_message(sid, "user", message)
        history = self._history(sid)
        system = system_prompt or session.get("system_prompt") or self.settings.system_prompt

        fallbacks: list[dict[str, Any]] = []
        attempts = 0
        started = time.monotonic()

        for name in self._candidates(preferred_provider):
            cfg = self.settings.provider(name)
            if cfg is None:
                continue
            if not cfg.configured:
                fallbacks.append({"provider": name, "kind": "misconfigured",
                                  "message": cfg.missing_reason() or "not configured"})
                continue
            if not self.breaker.allow(name):
                fallbacks.append({"provider": name, "kind": "circuit_open",
                                  "message": "circuit breaker open"})
                continue
            ok, reason = self.quota.allowed(name)
            if not ok:
                fallbacks.append({"provider": name, "kind": "quota",
                                  "message": f"daily quota reached ({reason})"})
                continue

            provider = Provider(cfg, self.settings)
            attempt = 0
            while True:
                attempt += 1
                attempts += 1
                t0 = time.monotonic()
                try:
                    text, usage = provider.chat(history, system, self.transport)
                except ProviderError as exc:
                    exc.provider = name
                    self._last_error[name] = f"{exc.kind}: {exc.message}"[:300]
                    fallbacks.append({"provider": name, "kind": exc.kind,
                                      "message": exc.message[:300], "attempt": attempt})
                    self.store.event("provider_error", name, sid,
                                     {"kind": exc.kind, "status": exc.status,
                                      "attempt": attempt, "message": exc.message[:200]})
                    if exc.kind == "quota":
                        self.quota.mark_exhausted(name, exc.message[:200] or "quota")
                        break
                    if exc.kind == "auth":
                        self.breaker.failure(name, exc.kind, exc.message)
                        break
                    if exc.kind == "rate_limit":
                        self.breaker.cooldown(name, exc.retry_after, exc.message)
                        if attempt <= self.settings.max_retries:
                            self._sleep(self._backoff(attempt - 1, exc.retry_after))
                            continue
                        break
                    if exc.retryable and attempt <= self.settings.max_retries:
                        self._sleep(self._backoff(attempt - 1, exc.retry_after))
                        continue
                    self.breaker.failure(name, exc.kind, exc.message)
                    break
                else:
                    latency = int((time.monotonic() - t0) * 1000)
                    self._latency[name] = latency
                    self._last_error.pop(name, None)
                    self.breaker.success(name)
                    self.quota.record(name, usage.get("tokens_in", 0), usage.get("tokens_out", 0))
                    note = None
                    real = [f for f in fallbacks if f["kind"] != "misconfigured"]
                    if real:
                        last = real[-1]
                        note = json.dumps({"from": last["provider"], "kind": last["kind"]},
                                          ensure_ascii=False)
                    self.store.add_message(sid, "assistant", text, provider=name,
                                           model=cfg.model, tokens_in=usage.get("tokens_in", 0),
                                           tokens_out=usage.get("tokens_out", 0), note=note)
                    self.store.touch_session(sid, name)
                    if fallbacks:
                        self.store.event("provider_switched", name, sid,
                                         {"from": fallbacks[-1]["provider"], "path": fallbacks})
                    return ChatResult(
                        session_id=sid,
                        reply=text,
                        provider=name,
                        model=cfg.model,
                        usage=usage,
                        fallbacks=fallbacks,
                        attempts=attempts,
                        latency_ms=int((time.monotonic() - started) * 1000),
                        memory_messages=len(history),
                    )

        self.store.event("all_failed", None, sid, {"attempts": fallbacks})
        raise AllProvidersFailed(fallbacks)

    # ---------- صحة ----------
    def provider_health(self, name: str) -> dict[str, Any]:
        cfg = self.settings.provider(name)
        snap = self.quota.snapshot(name)
        br = self.breaker.snapshot(name)
        health = "ok"
        if cfg is None or not cfg.configured:
            health = "unconfigured"
        elif br["state"] == "open":
            health = "down"
        elif snap["exhausted"]:
            health = "exhausted"
        elif br["state"] == "half_open":
            health = "degraded"
        return {
            "name": name,
            "label": cfg.label if cfg else name,
            "model": cfg.model if cfg else "",
            "configured": bool(cfg and cfg.configured),
            "missing": cfg.missing_reason() if cfg else "unknown",
            "health": health,
            "breaker": br,
            "quota": snap,
            "latency_ms": self._latency.get(name),
            "last_error": self._last_error.get(name),
            "notes": cfg.notes if cfg else "",
        }

    def health(self) -> dict[str, Any]:
        names = list(self.settings.order) + [n for n in self.settings.providers
                                             if n not in self.settings.order and n != "demo"]
        providers = [self.provider_health(n) for n in names]
        usable = [p for p in providers if p["health"] in ("ok", "degraded")]
        return {
            "status": "ok" if usable else "degraded",
            "time": self._now().isoformat(),
            "order": self.settings.order,
            "usable_providers": [p["name"] for p in usable],
            "providers": providers,
            "quota_resets_at": self.quota.resets_at(),
        }
