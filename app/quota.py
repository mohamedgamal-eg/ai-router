"""تتبع الحصص اليومية وإعادة التعيين عند منتصف الليل بالتوقيت المحلي."""
from __future__ import annotations

from datetime import datetime, time, timedelta
from typing import Any, Callable, Optional

from .config import Settings
from .store import Store


class Quota:
    """عداد الطلبات اليومية لكل مزود، مع إعادة تعيين تلقائية عند تغيّر اليوم."""

    def __init__(self, store: Store, settings: Settings, now_fn: Callable[[], datetime]):
        self.store = store
        self.settings = settings
        self._now = now_fn

    # ---------- الوقت ----------
    def now(self) -> datetime:
        return self._now()

    def day(self) -> str:
        """مفتاح اليوم الحالي بالتوقيت المحلي — تغيّره يعني إعادة تعيين تلقائية."""
        return self.now().strftime("%Y-%m-%d")

    def resets_at(self) -> str:
        now = self.now()
        tomorrow = (now + timedelta(days=1)).date()
        midnight = datetime.combine(tomorrow, time(0, 0, 0), tzinfo=now.tzinfo)
        return midnight.isoformat()

    # ---------- القراءة ----------
    def snapshot(self, provider: str) -> dict[str, Any]:
        cfg = self.settings.provider(provider)
        day = self.day()
        row = self.store.usage(provider, day)
        limit = cfg.daily_requests if cfg else 0
        used = int(row.get("requests") or 0)
        tokens = int(row.get("tokens_in") or 0) + int(row.get("tokens_out") or 0)
        token_limit = cfg.daily_tokens if cfg else 0
        exhausted = bool(row.get("exhausted"))
        reason = row.get("reason")
        if not exhausted and limit and used >= limit:
            exhausted, reason = True, "daily_requests"
        if not exhausted and token_limit and tokens >= token_limit:
            exhausted, reason = True, "daily_tokens"
        remaining = None if not limit else max(0, limit - used)
        return {
            "provider": provider,
            "day": day,
            "requests": used,
            "limit": limit,
            "remaining": remaining,
            "tokens": tokens,
            "token_limit": token_limit,
            "exhausted": exhausted,
            "reason": reason,
            "resets_at": self.resets_at(),
        }

    def allowed(self, provider: str) -> tuple[bool, Optional[str]]:
        snap = self.snapshot(provider)
        if snap["exhausted"]:
            return False, snap["reason"] or "exhausted"
        return True, None

    # ---------- الكتابة ----------
    def record(self, provider: str, tokens_in: int = 0, tokens_out: int = 0) -> None:
        self.store.usage_add(provider, self.day(), tokens_in, tokens_out)
        ok, reason = self.allowed(provider)
        if not ok:
            self.store.event("quota_reached", provider, None, {"reason": reason, "day": self.day()})

    def mark_exhausted(self, provider: str, reason: str) -> None:
        self.store.usage_exhaust(provider, self.day(), reason)
        self.store.event("quota_exhausted", provider, None, {"reason": reason, "day": self.day()})

    def all_snapshots(self) -> list[dict[str, Any]]:
        out = []
        for name in self.settings.order:
            out.append(self.snapshot(name))
        for name in self.settings.providers:
            if name not in self.settings.order and name != "demo":
                out.append(self.snapshot(name))
        return out

    def prune(self, keep_days: int = 14) -> int:
        cutoff = (self.now() - timedelta(days=keep_days)).strftime("%Y-%m-%d")
        return self.store.usage_prune(cutoff)
