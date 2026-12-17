"""شكل الطلب والرد لكل نوع مزود + تصنيف الأخطاء."""
from __future__ import annotations

import unittest

from app.config import load_settings
from app.errors import ProviderError, classify
from app.providers import HttpResponse, Provider, _retry_after

from .fakes import FakeTransport, ok_gemini, ok_openai
from .common import BASE_ENV


def build(name: str) -> Provider:
    env = dict(BASE_ENV)
    env["OPENROUTER_MODEL"] = "meta-llama/llama-3.3-70b-instruct:free"
    settings = load_settings(env=env)
    return Provider(settings.provider(name), settings)


HISTORY = [{"role": "user", "content": "سؤال أول"},
           {"role": "assistant", "content": "رد أول"},
           {"role": "user", "content": "سؤال تاني"}]


class PayloadShapeTest(unittest.TestCase):
    def test_openai_compatible_payload_and_headers(self):
        p = build("groq")
        t = FakeTransport().set_default("groq", ok_openai("تمام"))
        text, usage = p.chat(HISTORY, "أنت مساعد", t)
        self.assertEqual(text, "تمام")
        self.assertEqual(usage, {"tokens_in": 10, "tokens_out": 5})
        call = t.calls[0]
        self.assertTrue(call["url"].endswith("/chat/completions"))
        self.assertEqual(call["headers"]["Authorization"], "Bearer test-groq-key")
        msgs = call["payload"]["messages"]
        self.assertEqual(msgs[0], {"role": "system", "content": "أنت مساعد"})
        self.assertEqual([m["role"] for m in msgs], ["system", "user", "assistant", "user"])
        self.assertEqual(call["payload"]["model"], "qwen/qwen3.8-27b")

    def test_gemini_payload_uses_model_role_and_system_instruction(self):
        p = build("gemini")
        t = FakeTransport().set_default("gemini", ok_gemini("تمام"))
        text, usage = p.chat(HISTORY, "أنت مساعد", t)
        self.assertEqual(text, "تمام")
        self.assertEqual(usage, {"tokens_in": 12, "tokens_out": 6})
        call = t.calls[0]
        self.assertIn(":generateContent", call["url"])
        self.assertEqual(call["headers"]["x-goog-api-key"], "test-gemini-key")
        self.assertNotIn("key=", call["url"], "المفتاح مش في الـ URL")
        self.assertEqual([c["role"] for c in call["payload"]["contents"]],
                         ["user", "model", "user"])
        self.assertEqual(call["payload"]["systemInstruction"]["parts"][0]["text"], "أنت مساعد")

    def test_empty_response_raises_blocked(self):
        p = build("groq")
        t = FakeTransport().set_default("groq", HttpResponse(200, {}, {"choices": []}, ""))
        with self.assertRaises(ProviderError) as ctx:
            p.chat(HISTORY, "", t)
        self.assertEqual(ctx.exception.kind, "blocked")

    def test_gemini_safety_block(self):
        p = build("gemini")
        t = FakeTransport().set_default("gemini", HttpResponse(
            200, {}, {"candidates": [], "promptFeedback": {"blockReason": "SAFETY"}}, ""))
        with self.assertRaises(ProviderError) as ctx:
            p.chat(HISTORY, "", t)
        self.assertIn("SAFETY", str(ctx.exception))

    def test_retry_after_from_header_and_gemini_body(self):
        self.assertEqual(_retry_after(HttpResponse(429, {"Retry-After": "7"}, {}, "")), 7.0)
        gem = HttpResponse(429, {}, {"error": {"details": [{"retryDelay": "12s"}]}}, "")
        self.assertEqual(_retry_after(gem), 12.0)


class ClassifyTest(unittest.TestCase):
    CASES = [
        (429, "tokens per day (TPD) limit exceeded", "quota"),
        (429, "tokens per minute (TPM) exceeded", "rate_limit"),
        (429, "insufficient_quota: you exceeded your current quota", "quota"),
        (429, "free-models-per-day limit reached", "quota"),
        (401, "invalid api key", "auth"),
        (403, "forbidden", "auth"),
        (402, "payment required", "quota"),
        (500, "internal", "server"),
        (503, "unavailable", "server"),
        (400, "bad request", "bad_request"),
        (None, "", "network"),
    ]

    def test_classification(self):
        for status, body, expected in self.CASES:
            with self.subTest(status=status, body=body):
                self.assertEqual(classify(status, body, "x"), expected)


if __name__ == "__main__":
    unittest.main()


class MaxTokensOverrideTest(unittest.TestCase):
    """حد الرموز لكل مزود على حدة (يفيد المزودين بحصة صغيرة زي Groq)."""

    def test_provider_max_tokens_overrides_global(self):
        from .common import Harness
        from .fakes import ok_openai

        h = Harness(env={"GROQ_MAX_TOKENS": "400", "MAX_TOKENS": "1024"})
        try:
            h.transport.queue("groq", ok_openai("تمام"))
            h.router.chat("هلا")
            call = [c for c in h.transport.calls if c["provider"] == "groq"][0]
            self.assertEqual(call["payload"]["max_tokens"], 400)
        finally:
            h.close()

    def test_global_max_tokens_used_when_provider_has_none(self):
        from .common import Harness
        from .fakes import ok_openai

        h = Harness(env={"MAX_TOKENS": "777"})
        try:
            h.transport.queue("groq", ok_openai("تمام"))
            h.router.chat("هلا")
            call = [c for c in h.transport.calls if c["provider"] == "groq"][0]
            self.assertEqual(call["payload"]["max_tokens"], 777)
        finally:
            h.close()
