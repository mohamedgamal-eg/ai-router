"""عرض حقيقي للتبديل التلقائي وحفظ الذاكرة — بدون أي مفتاح وبدون إنترنت.

    python3 -m app.demo

يشتغل على مزودين وهميين: الأول يشتغل دورين ثم "ينفد حده اليومي"،
فينتقل الراوتر للتاني ويكمّل نفس المحادثة.
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta
from typing import Any

from .config import load_settings
from .providers import HttpResponse, Transport
from .router import Router
from .store import Store


class ScriptedTransport(Transport):
    """مزودان وهميان: groq يشتغل مرتين ثم 429 نفاد حصة، وgemini يرد دايمًا."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.groq_calls = 0

    def post(self, url: str, headers: dict[str, str], payload: dict[str, Any],
             timeout: float) -> HttpResponse:
        provider = "gemini" if "generativelanguage" in url else "groq"
        self.calls.append({"provider": provider, "payload": payload})
        if provider == "groq":
            self.groq_calls += 1
            if self.groq_calls > 2:
                return HttpResponse(429, {}, {"error": {
                    "message": "Rate limit reached for model llama-3.3-70b-versatile: "
                               "tokens per day (TPD) limit exceeded"}}, "")
            turns = len(payload.get("messages") or [])
            return HttpResponse(200, {}, {
                "choices": [{"message": {"content":
                    f"(Groq) وصلتني المحادثة كاملة ({turns} رسالة في السياق)."}}],
                "usage": {"prompt_tokens": 40, "completion_tokens": 20}}, "")
        turns = len(payload.get("contents") or [])
        return HttpResponse(200, {}, {
            "candidates": [{"content": {"parts": [{"text":
                f"(Gemini) كمّلت من نفس المحادثة، وعندي {turns} رسالة في السياق."}]}}],
            "usageMetadata": {"promptTokenCount": 55, "candidateTokensCount": 18,
                              "candidatesTokenCount": 18}}, "")

    def get(self, url: str, headers: dict[str, str], timeout: float) -> HttpResponse:  # pragma: no cover
        return HttpResponse(200, {}, {}, "")


def main() -> int:
    env = {
        "AI_ROUTER_ORDER": "groq,gemini",
        "GROQ_API_KEY": "demo-key-not-real",
        "GEMINI_API_KEY": "demo-key-not-real",
        "TZ_NAME": "Africa/Cairo",
        "MAX_RETRIES": "1",
        "RETRY_BASE_DELAY": "0",
        "DAILY_LIMIT_NOTE": "demo",
    }
    settings = load_settings(env=env)
    now = {"t": datetime(2026, 12, 16, 20, 0, tzinfo=settings.zone)}
    store = Store(":memory:", lambda: now["t"])
    transport = ScriptedTransport()
    router = Router(settings, store, transport=transport,
                    now_fn=lambda: now["t"], sleep_fn=lambda s: None)

    print("=" * 62)
    print("عرض AI Router: تبديل تلقائي مع الحفاظ على الذاكرة (بدون مفاتيح)")
    print("=" * 62)

    script = [
        "اسمي محمد، ودرست هندسة في القاهرة.",
        "افتكر اسمي ومكان دراستي.",
        "طيب قولي تاني: أنا مين؟",
    ]
    sid = None
    for i, msg in enumerate(script, 1):
        print(f"\n{i}) المستخدم: {msg}")
        result = router.chat(msg, session_id=sid)
        sid = result.session_id
        for fb in result.fallbacks:
            print(f"   ↪ تخطّي {fb['provider']}: {fb['kind']} — {fb['message'][:70]}")
        print(f"   ← {result.provider} ({result.model}): {result.reply}")
        print(f"   الذاكرة المرسلة للمزود: {result.memory_messages} رسالة")

    stored = store.messages(sid)
    print("\n" + "-" * 62)
    print(f"رسائل محفوظة في SQLite لنفس المحادثة: {len(stored)}")
    print("سجل التبديل:", [e["kind"] for e in store.events(20)])
    gemini = [c for c in transport.calls if c["provider"] == "gemini"]
    ok = bool(gemini) and len(gemini[0]["payload"].get("contents") or []) >= 3
    print("الذاكرة وصلت للمزود البديل كاملة:", "✔ نعم" if ok else "✘ لا")
    print("=" * 62)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
