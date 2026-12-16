"""الاختبار الأساسي: التبديل بين المزودين لا يفقد المحادثة."""
from __future__ import annotations

import unittest

from .common import Harness
from .fakes import err, ok_gemini, ok_openai

TPD_ERROR = err(429, "Rate limit reached for model llama-3.3-70b-versatile: "
                     "tokens per day (TPD) limit exceeded, please try again tomorrow")


class MemorySurvivesSwitchTest(unittest.TestCase):
    def setUp(self) -> None:
        self.h = Harness()

    def tearDown(self) -> None:
        self.h.close()

    def _start_conversation(self):
        h = self.h
        h.transport.queue("groq", ok_openai("أهلاً يا محمد، سجلت إنك درست هندسة في القاهرة."))
        h.transport.queue("groq", TPD_ERROR)
        h.transport.queue("gemini", ok_gemini("أنت محمد، ودرست هندسة في القاهرة."))
        r1 = h.router.chat("اسمي محمد ودرست هندسة في القاهرة")
        r2 = h.router.chat("إيه اسمي ودرست إيه؟", session_id=r1.session_id)
        return r1, r2

    def test_switch_mid_conversation_keeps_memory(self):
        r1, r2 = self._start_conversation()

        self.assertEqual(r1.provider, "groq")
        self.assertEqual(r2.provider, "gemini")
        self.assertEqual(r1.session_id, r2.session_id, "نفس المحادثة بعد التبديل")

        payload = self.h.transport.payloads("gemini")[0]
        contents = payload["contents"]
        self.assertEqual([c["role"] for c in contents], ["user", "model", "user"])
        joined = " ".join(c["parts"][0]["text"] for c in contents)
        self.assertIn("اسمي محمد", joined)
        self.assertIn("سجلت إنك درست هندسة", joined, "رد المزود الأول موجود في السياق")
        self.assertIn("إيه اسمي", joined)

        msgs = self.h.store.messages(r1.session_id)
        self.assertEqual([m["role"] for m in msgs],
                         ["user", "assistant", "user", "assistant"])
        self.assertEqual([m["provider"] for m in msgs], [None, "groq", None, "gemini"])

        kinds = [f["kind"] for f in r2.fallbacks]
        self.assertIn("quota", kinds)
        self.assertTrue(self.h.router.quota.snapshot("groq")["exhausted"])
        self.assertIn("provider_switched", [e["kind"] for e in self.h.store.events(20)])

    def test_original_provider_returns_after_daily_reset_with_full_memory(self):
        r1, _ = self._start_conversation()
        self.h.clock.advance(days=1)
        self.h.transport.queue("groq", ok_openai("محمد، هندسة في القاهرة."))

        r3 = self.h.router.chat("قولّي تاني باختصار", session_id=r1.session_id)

        self.assertEqual(r3.provider, "groq", "رجع للأول بعد إعادة تعيين اليوم")
        self.assertEqual(r3.session_id, r1.session_id)
        payload = self.h.transport.payloads("groq")[-1]
        roles = [m["role"] for m in payload["messages"]]
        self.assertEqual(roles, ["system", "user", "assistant", "user", "assistant", "user"])
        self.assertEqual(len(self.h.store.messages(r1.session_id)), 6)
        self.assertEqual(self.h.router.quota.snapshot("groq")["requests"], 1,
                         "العداد اتصفر مع اليوم الجديد")

    def test_third_provider_in_chain_gets_same_memory(self):
        h = Harness(order="groq,gemini,openrouter",
                    env={"OPENROUTER_API_KEY": "k3",
                         "OPENROUTER_MODEL": "meta-llama/llama-3.3-70b-instruct:free"})
        try:
            h.transport.queue("groq", ok_openai("أول رد"))
            h.transport.queue("groq", TPD_ERROR)
            h.transport.queue("gemini", err(429, "Quota exceeded for quota metric "
                                                 "generate_content_free_tier_requests, "
                                                 "quotaId: GenerateRequestsPerDayPerProjectPerModel"))
            h.transport.queue("openrouter", ok_openai("ثالث مزود، عندي السياق كله"))
            r1 = h.router.chat("رسالة أولى")
            r2 = h.router.chat("رسالة تانية", session_id=r1.session_id)
            self.assertEqual(r2.provider, "openrouter")
            messages = h.transport.payloads("openrouter")[0]["messages"]
            self.assertEqual([m["role"] for m in messages],
                             ["system", "user", "assistant", "user"])
            self.assertEqual(h.store.message_count(r1.session_id), 4)
            self.assertEqual({f["provider"] for f in r2.fallbacks}, {"groq", "gemini"})
        finally:
            h.close()


if __name__ == "__main__":
    unittest.main()
