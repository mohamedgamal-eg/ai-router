"""إعادة المحاولة: 429 مؤقت وtimeout يُعادوا، والخطأ الدائم لا."""
from __future__ import annotations

import unittest

from app.errors import ProviderError

from .common import Harness
from .fakes import err, ok_gemini, ok_openai


class RetryTest(unittest.TestCase):
    def test_rate_limit_then_success_same_provider(self):
        h = Harness()
        try:
            h.transport.queue("groq",
                              err(429, "Rate limit reached: tokens per minute (TPM) exceeded"),
                              ok_openai("نجحت من نفس المزود"))
            r = h.router.chat("مرحبا")
            self.assertEqual(r.provider, "groq")
            self.assertEqual(len(h.transport.calls_for("groq")), 2)
            self.assertEqual(len(h.sleeps), 1, "انتظار واحد بين المحاولتين")
            self.assertEqual(r.attempts, 2)
        finally:
            h.close()

    def test_timeout_is_retried(self):
        h = Harness()
        try:
            h.transport.queue("groq", ProviderError("", "timeout", "slow"),
                              ok_openai("بعد المحاولة التانية"))
            r = h.router.chat("مرحبا")
            self.assertEqual(r.provider, "groq")
            self.assertEqual(len(h.transport.calls_for("groq")), 2)
        finally:
            h.close()

    def test_server_errors_exhaust_retries_then_switch(self):
        h = Harness(env={"MAX_RETRIES": "2"})
        try:
            h.transport.queue("groq", err(500, "a"), err(500, "b"), err(500, "c"))
            h.transport.queue("gemini", ok_gemini("بديل"))
            r = h.router.chat("مرحبا")
            self.assertEqual(r.provider, "gemini")
            self.assertEqual(len(h.transport.calls_for("groq")), 3, "محاولة + 2 إعادة")
            self.assertEqual(len(h.sleeps), 2)
        finally:
            h.close()

    def test_bad_request_not_retried(self):
        h = Harness(env={"MAX_RETRIES": "3"})
        try:
            h.transport.queue("groq", err(400, "invalid model"))
            h.transport.queue("gemini", ok_gemini("بديل"))
            r = h.router.chat("مرحبا")
            self.assertEqual(len(h.transport.calls_for("groq")), 1)
            self.assertEqual(r.provider, "gemini")
        finally:
            h.close()


if __name__ == "__main__":
    unittest.main()
