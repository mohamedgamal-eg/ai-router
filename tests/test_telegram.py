"""اختبار تكامل بوت تيليجرام: السكرت، الشات المسموح، الذاكرة، والتقسيم."""
from __future__ import annotations

import json
import threading
import unittest
import urllib.error
import urllib.request

from app.main import build_server
from app.providers import HttpResponse
from app.telegram import TelegramBot, session_id_for, split_text

from .common import Harness
from .fakes import ok_openai

SECRET = "s3cr3t-hook"
MY_CHAT = 6779726660
OTHER_CHAT = 111222333


def tg_ok(text: str = "ok") -> HttpResponse:
    return HttpResponse(200, {}, {"ok": True, "result": {"message_id": 1}}, "")


def make_bot(h: Harness) -> TelegramBot:
    return TelegramBot(token="123:ABC", secret=SECRET, allowed_chats=[MY_CHAT],
                       router=h.router, transport=h.transport)


class SecretTest(unittest.TestCase):
    def test_secret_must_match_path_and_header(self):
        h = Harness()
        try:
            bot = make_bot(h)
            self.assertTrue(bot.secret_ok(SECRET))
            self.assertTrue(bot.secret_ok(SECRET, SECRET))
            self.assertFalse(bot.secret_ok("wrong"))
            self.assertFalse(bot.secret_ok(""))
            self.assertFalse(bot.secret_ok(None))
            self.assertFalse(bot.secret_ok(SECRET, "wrong-header"))
            empty = TelegramBot("t", "", [MY_CHAT], h.router, h.transport)
            self.assertFalse(empty.secret_ok(""), "سكرت فاضي مش بيسمح")
        finally:
            h.close()


class ChatGuardTest(unittest.TestCase):
    def test_other_chat_is_ignored_and_nothing_is_sent(self):
        h = Harness()
        try:
            bot = make_bot(h)
            result = bot.handle_update({"message": {"chat": {"id": OTHER_CHAT}, "text": "مرحبا"}})
            self.assertEqual(result.get("ignored"), "chat_not_allowed")
            self.assertEqual(h.transport.calls, [], "مفيش أي نداء لمزود ولا لتيليجرام")
            self.assertEqual(h.store.list_sessions(), [], "مفيش محادثة اتخزنت")
        finally:
            h.close()

    def test_allowed_chat_answers_through_router_and_replies(self):
        h = Harness()
        try:
            h.transport.queue("groq", ok_openai("أهلاً يا محمد"))
            h.transport.set_default("telegram", tg_ok())
            bot = make_bot(h)
            result = bot.handle_update({"message": {"chat": {"id": MY_CHAT}, "text": "هلا"}})
            self.assertTrue(result["ok"])
            self.assertEqual(result["provider"], "groq")
            self.assertEqual(result["session_id"], session_id_for(MY_CHAT))
            tg_calls = [c for c in h.transport.calls if c["provider"] == "telegram"]
            self.assertEqual(len(tg_calls), 1)
            self.assertEqual(tg_calls[0]["payload"]["chat_id"], MY_CHAT)
            self.assertEqual(tg_calls[0]["payload"]["text"], "أهلاً يا محمد")
            self.assertIn("123:ABC", tg_calls[0]["url"])
        finally:
            h.close()

    def test_second_message_reuses_the_same_session_memory(self):
        h = Harness()
        try:
            h.transport.queue("groq", ok_openai("تمام"), ok_openai("اسمك محمد"))
            h.transport.set_default("telegram", tg_ok())
            bot = make_bot(h)
            bot.handle_update({"message": {"chat": {"id": MY_CHAT}, "text": "اسمي محمد"}})
            bot.handle_update({"message": {"chat": {"id": MY_CHAT}, "text": "اسمي ايه؟"}})
            sessions = h.store.list_sessions()
            self.assertEqual(len(sessions), 1, "شات واحد = محادثة واحدة")
            sid = sessions[0]["id"]
            self.assertEqual(sid, session_id_for(MY_CHAT))
            msgs = h.store.messages(sid)
            self.assertEqual([m["role"] for m in msgs], ["user", "assistant", "user", "assistant"])
            groq_calls = [c for c in h.transport.calls if c["provider"] == "groq"]
            second_prompt = groq_calls[1]["payload"]
            self.assertIn("اسمي محمد", json.dumps(second_prompt, ensure_ascii=False),
                          "الرسالة القديمة اتبعتت مع الطلب الجديد")
        finally:
            h.close()

    def test_start_command_sends_welcome_without_calling_a_provider(self):
        h = Harness()
        try:
            h.transport.set_default("telegram", tg_ok())
            bot = make_bot(h)
            result = bot.handle_update({"message": {"chat": {"id": MY_CHAT}, "text": "/start"}})
            self.assertEqual(result.get("command"), "start")
            self.assertEqual([c["provider"] for c in h.transport.calls], ["telegram"])
        finally:
            h.close()


class SplitTest(unittest.TestCase):
    def test_long_reply_is_split_under_the_limit(self):
        text = "\n".join(f"سطر رقم {i}" for i in range(900))
        parts = split_text(text, size=500)
        self.assertGreater(len(parts), 1)
        for part in parts:
            self.assertLessEqual(len(part), 500)
        self.assertEqual("".join(p.replace("\n", "") for p in parts).replace(" ", ""),
                         text.replace("\n", "").replace(" ", ""))

    def test_empty_reply_sends_nothing(self):
        self.assertEqual(split_text("   "), [])


class WebhookHttpTest(unittest.TestCase):
    def setUp(self) -> None:
        self.h = Harness(env={
            "TELEGRAM_BOT_TOKEN": "123:ABC",
            "TELEGRAM_WEBHOOK_SECRET": SECRET,
            "TELEGRAM_ALLOWED_CHAT_ID": str(MY_CHAT),
        })
        self.app, self.httpd = build_server(
            self.h.settings, store=self.h.store, transport=self.h.transport,
            now_fn=self.h.clock.now, sleep_fn=lambda s: None, host="127.0.0.1", port=0)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.h.close()

    def post(self, path: str, body: dict, headers=None):
        data = json.dumps(body).encode("utf-8")
        hdrs = {"Content-Type": "application/json"}
        if headers:
            hdrs.update(headers)
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data,
                                     method="POST", headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8")
            return exc.code, (json.loads(raw) if raw.strip().startswith("{") else raw)

    def test_wrong_or_missing_secret_is_404(self):
        status, _ = self.post("/hook/wrong-secret",
                              {"message": {"chat": {"id": MY_CHAT}, "text": "هلا"}})
        self.assertEqual(status, 404)
        status, _ = self.post("/hook/" + SECRET,
                              {"message": {"chat": {"id": MY_CHAT}, "text": "هلا"}},
                              headers={"X-Telegram-Bot-Api-Secret-Token": "nope"})
        self.assertEqual(status, 404, "هيدر سكرت غلط بيرفض كمان")
        self.assertEqual(self.h.transport.calls, [])

    def test_webhook_needs_no_api_token_but_other_api_still_does(self):
        h = Harness(env={"API_TOKEN": "code-123", "TELEGRAM_BOT_TOKEN": "123:ABC",
                         "TELEGRAM_WEBHOOK_SECRET": SECRET,
                         "TELEGRAM_ALLOWED_CHAT_ID": str(MY_CHAT)})
        try:
            h.transport.queue("groq", ok_openai("أهلاً"))
            h.transport.set_default("telegram", tg_ok())
            app, httpd = build_server(h.settings, store=h.store, transport=h.transport,
                                      now_fn=h.clock.now, sleep_fn=lambda s: None,
                                      host="127.0.0.1", port=0)
            port = httpd.server_address[1]
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            try:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/hook/{SECRET}",
                    data=json.dumps({"message": {"chat": {"id": MY_CHAT}, "text": "هلا"}}).encode(),
                    method="POST", headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=10) as resp:
                    self.assertEqual(resp.status, 200)
                    payload = json.loads(resp.read().decode())
                self.assertEqual(payload.get("provider"), "groq")
                # الـ API لسه محمي بالكود
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=10)
                    self.fail("المفروض 401")
                except urllib.error.HTTPError as exc:
                    self.assertEqual(exc.code, 401)
            finally:
                httpd.shutdown()
                httpd.server_close()
        finally:
            h.close()

    def test_allowed_update_gets_an_answer_over_telegram(self):
        self.h.transport.queue("groq", ok_openai("أهلاً يا محمد"))
        self.h.transport.set_default("telegram", tg_ok())
        status, payload = self.post("/hook/" + SECRET,
                                    {"message": {"chat": {"id": MY_CHAT}, "text": "هلا"}})
        self.assertEqual(status, 200)
        self.assertEqual(payload.get("provider"), "groq")
        tg = [c for c in self.h.transport.calls if c["provider"] == "telegram"]
        self.assertEqual(tg[0]["payload"]["text"], "أهلاً يا محمد")

    def test_foreign_chat_gets_200_but_no_reply(self):
        status, payload = self.post("/hook/" + SECRET,
                                    {"message": {"chat": {"id": OTHER_CHAT}, "text": "هلا"}})
        self.assertEqual(status, 200)
        self.assertEqual(payload.get("ignored"), "chat_not_allowed")
        self.assertEqual(self.h.transport.calls, [])


if __name__ == "__main__":
    unittest.main()
