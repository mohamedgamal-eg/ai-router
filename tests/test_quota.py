"""الحصص اليومية: السقف، إعادة التعيين، وحد التوكنز."""
from __future__ import annotations

import unittest

from .common import Harness
from .fakes import ok_gemini, ok_openai


class QuotaTest(unittest.TestCase):
    def test_daily_request_limit_switches_provider(self):
        h = Harness(env={"GROQ_DAILY_REQUESTS": "2"})
        try:
            h.transport.set_default("groq", ok_openai("من Groq"))
            h.transport.set_default("gemini", ok_gemini("من Gemini"))
            r1 = h.router.chat("رسالة 1")
            r2 = h.router.chat("رسالة 2", session_id=r1.session_id)
            self.assertEqual((r1.provider, r2.provider), ("groq", "groq"))

            r3 = h.router.chat("رسالة 3", session_id=r1.session_id)
            self.assertEqual(r3.provider, "gemini")
            self.assertEqual(len(h.transport.calls_for("groq")), 2, "مش بنضرب المزود المنتهي تاني")

            snap = h.router.quota.snapshot("groq")
            self.assertEqual(snap["limit"], 2)
            self.assertEqual(snap["requests"], 2)
            self.assertEqual(snap["remaining"], 0)
            self.assertTrue(snap["exhausted"])
            self.assertEqual(snap["reason"], "daily_requests")
        finally:
            h.close()

    def test_resets_at_next_midnight_local_time(self):
        h = Harness()
        try:
            snap = h.router.quota.snapshot("groq")
            self.assertEqual(snap["day"], "2026-12-16")
            self.assertTrue(snap["resets_at"].startswith("2026-12-17T00:00:00"),
                            snap["resets_at"])
        finally:
            h.close()

    def test_day_rollover_clears_exhaustion(self):
        h = Harness(env={"GROQ_DAILY_REQUESTS": "1"})
        try:
            h.transport.set_default("groq", ok_openai("من Groq"))
            h.transport.set_default("gemini", ok_gemini("من Gemini"))
            h.router.chat("أول")
            self.assertTrue(h.router.quota.snapshot("groq")["exhausted"])
            h.clock.advance(days=1)
            snap = h.router.quota.snapshot("groq")
            self.assertFalse(snap["exhausted"])
            self.assertEqual(snap["requests"], 0)
            self.assertEqual(snap["day"], "2026-12-17")
        finally:
            h.close()

    def test_token_limit_exhausts_provider(self):
        h = Harness(env={"GROQ_DAILY_TOKENS": "10"})
        try:
            h.transport.set_default("groq", ok_openai("رد", tin=10, tout=2))
            h.transport.set_default("gemini", ok_gemini("بديل"))
            h.router.chat("أول")
            snap = h.router.quota.snapshot("groq")
            self.assertTrue(snap["exhausted"])
            self.assertEqual(snap["reason"], "daily_tokens")
            r2 = h.router.chat("تاني")
            self.assertEqual(r2.provider, "gemini")
        finally:
            h.close()


if __name__ == "__main__":
    unittest.main()
