"""الذاكرة على Turso: نفس الكود، ونفس المحادثة بعد "إعادة تشغيل" كاملة."""
from __future__ import annotations

import os
import tempfile
import unittest

from app.config import load_settings
from app.router import Router
from app.turso_store import TursoStore

from .common import BASE_ENV, Clock
from .fake_turso import FakeTurso
from .fakes import FakeTransport, err, ok_gemini, ok_openai

TPD = err(429, "tokens per day (TPD) limit exceeded")


class TursoStoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeTurso()
        self.addCleanup(self.fake.stop)
        self.settings = load_settings(env=dict(BASE_ENV))
        self.clock = Clock(zone=self.settings.zone)
        self.store = self._new_store()
        self.transport = FakeTransport()
        self.router = Router(self.settings, self.store, transport=self.transport,
                             now_fn=self.clock.now, sleep_fn=lambda s: None)

    def _new_store(self) -> TursoStore:
        """مخزن جديد على نفس قاعدة البيانات = عملية جديدة بعد إعادة تشغيل."""
        return TursoStore(self.fake.url, "test-token", self.clock.now)

    def test_uses_http_pipeline_with_bearer_token(self):
        self.assertTrue(self.fake.requests, "المخزن لازم يتكلم HTTP مع قاعدة البيانات")
        self.assertEqual(self.fake.auth_headers[0], "Bearer test-token")
        first = self.fake.requests[0]
        self.assertEqual(first["requests"][-1]["type"], "close")

    def test_schema_is_idempotent_across_restarts(self):
        second = self._new_store()          # إنشاء تاني على نفس القاعدة مايفشلش
        self.assertIsNotNone(second)
        self.assertEqual(self.store.get_session("nonexistent"), None)

    def test_memory_survives_switch_and_process_restart(self):
        self.transport.queue("groq", ok_openai("أهلاً يا محمد، سجلت إنك درست هندسة."))
        self.transport.queue("groq", TPD)
        self.transport.queue("gemini", ok_gemini("أنت محمد، ودرست هندسة."))

        r1 = self.router.chat("اسمي محمد ودرست هندسة")
        r2 = self.router.chat("إيه اسمي؟", session_id=r1.session_id)
        self.assertEqual((r1.provider, r2.provider), ("groq", "gemini"))

        # ---- إعادة تشغيل: عملية جديدة، مخزن جديد، نفس قاعدة البيانات ----
        fresh_store = self._new_store()
        session = fresh_store.get_session(r1.session_id)
        self.assertIsNotNone(session, "الجلسة لازم تفضل موجودة بعد إعادة التشغيل")
        messages = fresh_store.messages(r1.session_id)
        self.assertEqual([m["role"] for m in messages],
                         ["user", "assistant", "user", "assistant"])
        self.assertEqual([m["provider"] for m in messages], [None, "groq", None, "gemini"])
        self.assertIn("اسمي محمد", messages[0]["content"])

        # ومحادثة جديدة على المخزن الجديد بترجع نفس الذاكرة للمزود
        router2 = Router(self.settings, fresh_store, transport=self.transport,
                         now_fn=self.clock.now, sleep_fn=lambda s: None)
        self.transport.queue("gemini", ok_gemini("لسه فاكر."))
        r3 = router2.chat("افتكرني؟", session_id=r1.session_id)
        payload = self.transport.payloads("gemini")[-1]
        contents = payload["contents"]
        self.assertEqual([c["role"] for c in contents],
                         ["user", "model", "user", "model", "user"])
        joined = " ".join(c["parts"][0]["text"] for c in contents)
        self.assertIn("سجلت إنك درست هندسة", joined, "رد المزود الأول لسه في الذاكرة")
        self.assertEqual(r3.session_id, r1.session_id)

    def test_quota_state_persists_across_restart(self):
        self.transport.queue("groq", ok_openai("تمام"))
        self.transport.queue("groq", TPD)
        self.transport.queue("gemini", ok_gemini("بديل"))
        r1 = self.router.chat("أول")
        self.router.chat("تاني", session_id=r1.session_id)
        self.assertTrue(self.router.quota.snapshot("groq")["exhausted"])

        fresh = self._new_store()
        router2 = Router(self.settings, fresh, transport=self.transport,
                         now_fn=self.clock.now, sleep_fn=lambda s: None)
        self.assertTrue(router2.quota.snapshot("groq")["exhausted"],
                        "الحصة اليومية لسه مقفولة بعد إعادة التشغيل")

    def test_breaker_state_persists_across_restart(self):
        self.settings.breaker_threshold = 1
        self.settings.max_retries = 0
        router = Router(self.settings, self.store, transport=self.transport,
                        now_fn=self.clock.now, sleep_fn=lambda s: None)
        self.transport.set_default("groq", err(500, "boom"))
        with self.assertRaises(Exception):
            router.chat("أول")
        self.assertEqual(router.breaker.snapshot("groq")["state"], "open")

        fresh = self._new_store()
        router2 = Router(self.settings, fresh, transport=self.transport,
                         now_fn=self.clock.now, sleep_fn=lambda s: None)
        self.assertEqual(router2.breaker.snapshot("groq")["state"], "open")

    def test_local_disk_is_never_touched(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "router.db")
            settings = load_settings(env=dict(BASE_ENV))
            settings.db_path = db_path
            store = TursoStore(self.fake.url, "test-token", self.clock.now)
            router = Router(settings, store, transport=self.transport,
                            now_fn=self.clock.now, sleep_fn=lambda s: None)
            self.transport.queue("groq", ok_openai("من غير قرص"))
            router.chat("هلا")
            self.assertFalse(os.path.exists(db_path), "مفيش ملف محلي خالص")


class MakeStoreTest(unittest.TestCase):
    def test_factory_picks_turso_when_configured(self):
        from app.store import Store, make_store
        fake = FakeTurso()
        self.addCleanup(fake.stop)
        env = dict(BASE_ENV)
        env.update({"TURSO_DATABASE_URL": fake.url, "TURSO_AUTH_TOKEN": "tok"})
        settings = load_settings(env=env)
        self.assertEqual(settings.turso_url, fake.url)
        store = make_store(settings, Clock(zone=settings.zone).now)
        self.assertIsInstance(store, TursoStore)

        plain = load_settings(env=dict(BASE_ENV))
        plain.db_path = ":memory:"
        self.assertIsInstance(make_store(plain, Clock(zone=plain.zone).now), Store)


if __name__ == "__main__":
    unittest.main()
