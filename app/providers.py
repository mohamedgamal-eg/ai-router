"""محولات المزودين: OpenAI-متوافق و Gemini الأصلي، مع نقل HTTP قابل للاستبدال."""
from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Optional

from .config import ProviderConfig, Settings
from .errors import ProviderError, classify


@dataclass
class HttpResponse:
    status: int
    headers: dict[str, str] = field(default_factory=dict)
    data: Any = None
    text: str = ""

    def header(self, name: str) -> Optional[str]:
        for k, v in self.headers.items():
            if k.lower() == name.lower():
                return v
        return None


class Transport:
    """الواجهة الافتراضية للنقل. الاختبارات تستبدلها بنقل وهمي."""

    def post(self, url: str, headers: dict[str, str], payload: dict[str, Any],
             timeout: float) -> HttpResponse:  # pragma: no cover - واجهة
        raise NotImplementedError

    def get(self, url: str, headers: dict[str, str], timeout: float) -> HttpResponse:  # pragma: no cover
        raise NotImplementedError


class HttpTransport(Transport):
    """تنفيذ حقيقي بـ urllib (بدون مكتبات خارجية)."""

    def _request(self, method: str, url: str, headers: dict[str, str],
                 payload: Optional[dict[str, Any]], timeout: float) -> HttpResponse:
        body = None
        hdrs = {"User-Agent": "ai-router/1.0", "Accept": "application/json"}
        hdrs.update(headers)
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
                try:
                    data = json.loads(raw) if raw else {}
                except json.JSONDecodeError:
                    data = None
                return HttpResponse(int(resp.status), dict(resp.headers), data, raw)
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace") if exc.fp else ""
            try:
                data = json.loads(raw) if raw else None
            except json.JSONDecodeError:
                data = None
            return HttpResponse(int(exc.code), dict(exc.headers or {}), data, raw)
        except (socket.timeout, TimeoutError) as exc:
            raise ProviderError("", "timeout", f"timeout: {exc}") from exc
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            kind = "timeout" if isinstance(reason, (socket.timeout, TimeoutError)) else "network"
            raise ProviderError("", kind, f"network error: {reason}") from exc
        except OSError as exc:
            raise ProviderError("", "network", f"network error: {exc}") from exc

    def post(self, url: str, headers: dict[str, str], payload: dict[str, Any],
             timeout: float) -> HttpResponse:
        return self._request("POST", url, headers, payload, timeout)

    def get(self, url: str, headers: dict[str, str], timeout: float) -> HttpResponse:
        return self._request("GET", url, headers, None, timeout)


def _retry_after(resp: HttpResponse) -> Optional[float]:
    """قراءة مدة الانتظار من الهيدر أو من جسم الرد (Gemini يرجّع retryDelay)."""
    raw = resp.header("retry-after")
    if raw:
        try:
            return float(raw)
        except ValueError:
            pass
    data = resp.data or {}
    if isinstance(data, dict):
        err = data.get("error") if isinstance(data.get("error"), dict) else {}
        details = err.get("details") or data.get("details") or []
        if isinstance(details, list):
            for item in details:
                if isinstance(item, dict) and "retryDelay" in item:
                    value = str(item["retryDelay"]).rstrip("s")
                    try:
                        return float(value)
                    except ValueError:
                        return None
    return None


def _error_message(resp: HttpResponse) -> str:
    data = resp.data
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])
        if isinstance(err, str):
            return err
        if data.get("message"):
            return str(data["message"])
    return (resp.text or "")[:400] or f"HTTP {resp.status}"


class Provider:
    """مزود واحد: بناء الطلب، إرساله، وتحويل الرد إلى نص + استهلاك."""

    def __init__(self, cfg: ProviderConfig, settings: Settings):
        self.cfg = cfg
        self.settings = settings

    # ---------- بناء ----------
    def _openai_request(self, messages: list[dict[str, Any]], system: str):
        msgs: list[dict[str, Any]] = []
        if system:
            msgs.append({"role": "system", "content": system})
        for m in messages:
            role = m["role"]
            if role not in ("user", "assistant"):
                continue
            msgs.append({"role": role, "content": m["content"]})
        payload = {
            "model": self.cfg.model,
            "messages": msgs,
            "temperature": self.settings.temperature,
            "max_tokens": self.cfg.max_tokens or self.settings.max_tokens,
            "stream": False,
        }
        url = f"{self.cfg.base_url}/chat/completions"
        headers = {"Authorization": f"Bearer {self.cfg.api_key}"} if self.cfg.api_key else {}
        headers.update(self.cfg.extra_headers)
        return url, headers, payload

    def _gemini_request(self, messages: list[dict[str, Any]], system: str):
        contents = []
        for m in messages:
            role = "model" if m["role"] == "assistant" else "user"
            contents.append({"role": role, "parts": [{"text": m["content"]}]})
        payload: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {
                "temperature": self.settings.temperature,
                "maxOutputTokens": self.cfg.max_tokens or self.settings.max_tokens,
            },
        }
        if system:
            payload["systemInstruction"] = {"parts": [{"text": system}]}
        url = f"{self.cfg.base_url}/v1beta/models/{self.cfg.model}:generateContent"
        headers = {"x-goog-api-key": self.cfg.api_key} if self.cfg.api_key else {}
        return url, headers, payload

    # ---------- تحليل ----------
    def _openai_parse(self, resp: HttpResponse) -> tuple[str, dict[str, int]]:
        data = resp.data or {}
        choices = data.get("choices") or []
        if not choices:
            raise ProviderError(self.cfg.name, "blocked", "empty choices in response")
        msg = choices[0].get("message") or {}
        text = msg.get("content")
        if isinstance(text, list):  # بعض المزودين يرجّعون أجزاء
            text = "".join(part.get("text", "") for part in text if isinstance(part, dict))
        text = (text or "").strip()
        if not text:
            raise ProviderError(self.cfg.name, "blocked", "empty content in response")
        usage = data.get("usage") or {}
        return text, {
            "tokens_in": int(usage.get("prompt_tokens") or 0),
            "tokens_out": int(usage.get("completion_tokens") or 0),
        }

    def _gemini_parse(self, resp: HttpResponse) -> tuple[str, dict[str, int]]:
        data = resp.data or {}
        candidates = data.get("candidates") or []
        if not candidates:
            feedback = data.get("promptFeedback") or {}
            raise ProviderError(self.cfg.name, "blocked",
                                f"no candidates ({feedback.get('blockReason') or 'unknown'})")
        parts = ((candidates[0].get("content") or {}).get("parts")) or []
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
        if not text:
            reason = candidates[0].get("finishReason") or "empty"
            raise ProviderError(self.cfg.name, "blocked", f"empty content ({reason})")
        usage = data.get("usageMetadata") or {}
        return text, {
            "tokens_in": int(usage.get("promptTokenCount") or 0),
            "tokens_out": int(usage.get("candidatesTokenCount") or 0),
        }

    # ---------- الإرسال ----------
    def chat(self, messages: list[dict[str, Any]], system: str,
             transport: Transport) -> tuple[str, dict[str, int]]:
        if self.cfg.kind == "local":
            return self._local_reply(messages), {"tokens_in": 0, "tokens_out": 0}

        if self.cfg.kind == "gemini":
            url, headers, payload = self._gemini_request(messages, system)
            parse = self._gemini_parse
        else:
            url, headers, payload = self._openai_request(messages, system)
            parse = self._openai_parse

        try:
            resp = transport.post(url, headers, payload, self.settings.request_timeout)
        except ProviderError as exc:
            exc.provider = self.cfg.name
            raise

        if resp.status >= 400:
            msg = _error_message(resp)
            kind = classify(resp.status, resp.text, self.cfg.name, msg)
            raise ProviderError(self.cfg.name, kind, msg, status=resp.status,
                                retry_after=_retry_after(resp), body=resp.text[:1000])
        return parse(resp)

    def _local_reply(self, messages: list[dict[str, Any]]) -> str:
        """وضع تجريبي بدون إنترنت: يرد محليًا ويُظهر أن الذاكرة كاملة."""
        users = [m for m in messages if m["role"] == "user"]
        last = users[-1]["content"] if users else ""
        return (f"[وضع تجريبي] عندي {len(messages)} رسالة في ذاكرة المحادثة. "
                f"آخر رسالة: {last}")
