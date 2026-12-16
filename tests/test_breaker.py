"""Circuit breaker: يفتح بعد تكرار الفشل، يستكشف بعد التهدئة، ويقفل عند النجاح."""
from __future__ import annotations

import unittest

from app.errors import AllProvidersFailed

from .common import Harness
from .fakes import err, ok_openai


class BreakerTest(unittest.TestCase):
    def test_opens_after_threshold_and_skips_provider(self):
        h = Harness(order="groq", env={"MAX_RETRIES": "0", "BREAKER_THRESHOLD": "2"})
        try:
            h.transport.set_default("groq", err(500, "internal error"))
            sid = None
            with self.assertRaises(AllProvidersFailed) as ctx:
                sid = h.router.chat("أول").session_id
            self.assertEqual(h.router.breaker.snapshot("groq")["state"], "closed")

            with self.assertRaises(AllProvidersFailed):
                h.router.chat("تاني", session_id=sid)
            self.assertEqual(h.router.breaker.snapshot("groq")["state"], "open")

            calls_before = len(h.transport.calls)
            with self.assertRaises(AllProvidersFailed) as ctx2:
                h.router.chat("تالت")
            self.assertEqual(len(h.transport.calls), calls_before, "القاطع المفتوح يمنع الطلب")
            self.assertIn("circuit_open", [a["kind"] for a in ctx2.exception.attempts])
        finally:
            h.close()

    def test_half_open_probe_closes_on_success(self):
        h = Harness(order="groq", env={"MAX_RETRIES": "0", "BREAKER_THRESHOLD": "1",
                                       "BREAKER_COOLDOWN": "60"})
        try:
            h.transport.queue("groq", err(500, "boom"), ok_openai("رجعت"))
            with self.assertRaises(AllProvidersFailed):
                h.router.chat("أول")
            self.assertEqual(h.router.breaker.snapshot("groq")["state"], "open")

            h.clock.advance(seconds=61)
            self.assertTrue(h.router.breaker.allow("groq"))
            self.assertEqual(h.router.breaker.snapshot("groq")["state"], "half_open")

            r = h.router.chat("تاني")
            self.assertEqual(r.provider, "groq")
            self.assertEqual(h.router.breaker.snapshot("groq")["state"], "closed")
        finally:
            h.close()

    def test_auth_error_opens_immediately_with_long_cooldown(self):
        h = Harness(order="groq", env={"MAX_RETRIES": "0", "BREAKER_THRESHOLD": "5",
                                       "BREAKER_AUTH_COOLDOWN": "3600"})
        try:
            h.transport.set_default("groq", err(401, "invalid api key"))
            with self.assertRaises(AllProvidersFailed):
                h.router.chat("أول")
            snap = h.router.breaker.snapshot("groq")
            self.assertEqual(snap["state"], "open")
            self.assertTrue(snap["next_probe"].startswith("2026-12-16T21:00"),
                            snap["next_probe"])
        finally:
            h.close()


if __name__ == "__main__":
    unittest.main()
