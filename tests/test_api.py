"""اختبار الـ REST API والواجهة على خادم حقيقي (منفذ عشوائي)."""
from __future__ import annotations

import json
import threading
import unittest
import urllib.error
import urllib.request

from app.main import build_server

from .common import Harness
from .fakes import err, ok_gemini, ok_openai


class ApiTest(unittest.TestCase):
    def setUp(self) -> None:
        self.h = Harness()
        self.app, self.httpd = build_server(
            self.h.settings, store=self.h.store, transport=self.h.transport,
            now_fn=self.h.clock.now, sleep_fn=lambda s: None, host="127.0.0.1", port=0)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.h.close()

    def req(self, method: str, path: str, body=None, headers=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        hdrs = {"Content-Type": "application/json"}
        if headers:
            hdrs.update(headers)
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}",
                                         data=data, method=method, headers=hdrs)
        try:
            with urllib.request.urlopen(request, timeout=10) as resp:
                raw = resp.read().decode("utf-8")
                ctype = resp.headers.get("Content-Type", "")
                return resp.status, (json.loads(raw) if "json" in ctype else raw)
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8")
            return exc.code, (json.loads(raw) if raw.strip().startswith("{") else raw)

    def test_health_and_providers(self):
        status, data = self.req("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(data["order"], ["groq", "gemini"])
        names = [p["name"] for p in data["providers"]]
        self.assertIn("groq", names)
        self.assertIn("groq", data["usable_providers"])
        groq = next(p for p in data["providers"] if p["name"] == "groq")
        self.assertTrue(groq["configured"])
        self.assertNotIn("api_key", json.dumps(data), "مفيش أي مفتاح في الرد")

        status, provs = self.req("GET", "/api/providers")
        self.assertEqual(status, 200)
        self.assertNotIn("test-groq-key", json.dumps(provs))

    def test_chat_switch_through_http_and_session_read_back(self):
        self.h.transport.queue("groq", ok_openai("أهلاً يا محمد"))
        self.h.transport.queue("groq", err(429, "tokens per day (TPD) limit exceeded"))
        self.h.transport.queue("gemini", ok_gemini("أنت محمد، كمّلت من نفس المحادثة"))

        status, r1 = self.req("POST", "/api/chat", {"message": "اسمي محمد"})
        self.assertEqual(status, 200)
        self.assertEqual(r1["provider"], "groq")

        status, r2 = self.req("POST", "/api/chat",
                              {"message": "إيه اسمي؟", "session_id": r1["session_id"]})
        self.assertEqual(status, 200)
        self.assertEqual(r2["provider"], "gemini")
        self.assertEqual(r2["session_id"], r1["session_id"])
        self.assertTrue(any(f["kind"] == "quota" for f in r2["fallbacks"]))
        self.assertIn("محمد", r2["reply"])

        status, session = self.req("GET", f"/api/sessions/{r1['session_id']}")
        self.assertEqual(status, 200)
        self.assertEqual(len(session["messages"]), 4)

        status, listing = self.req("GET", "/api/sessions")
        self.assertEqual(status, 200)
        self.assertEqual(len(listing["sessions"]), 1)

    def test_ui_is_arabic_rtl(self):
        status, html = self.req("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn('lang="ar"', html)
        self.assertIn('dir="rtl"', html)
        self.assertIn("AI Router", html)
        self.assertIn("الحصص", html)
        status, _ = self.req("GET", "/api/version")
        self.assertEqual(status, 200)

    def test_all_providers_failed_returns_503_with_attempts(self):
        self.h.transport.set_default("groq", err(500, "boom"))
        self.h.transport.set_default("gemini", err(503, "down"))
        status, data = self.req("POST", "/api/chat", {"message": "مرحبا"})
        self.assertEqual(status, 503)
        self.assertEqual(data["error"]["code"], "all_providers_failed")
        self.assertEqual(len(data["error"]["attempts"]) >= 2, True)

    def test_empty_message_rejected(self):
        status, data = self.req("POST", "/api/chat", {"message": "   "})
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "empty_message")

    def test_delete_session(self):
        self.h.transport.queue("groq", ok_openai("أهلاً"))
        status, r1 = self.req("POST", "/api/chat", {"message": "هلا"})
        self.assertEqual(status, 200)
        status, data = self.req("DELETE", f"/api/sessions/{r1['session_id']}")
        self.assertEqual(status, 200)
        self.assertTrue(data["deleted"])
        status, _ = self.req("GET", f"/api/sessions/{r1['session_id']}")
        self.assertEqual(status, 404)


class AuthTest(unittest.TestCase):
    def setUp(self) -> None:
        self.h = Harness(env={"API_TOKEN": "s3cret"})
        self.app, self.httpd = build_server(
            self.h.settings, store=self.h.store, transport=self.h.transport,
            now_fn=self.h.clock.now, sleep_fn=lambda s: None, host="127.0.0.1", port=0)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.h.close()

    def _get(self, path, headers=None):
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", headers=headers or {})
        try:
            with urllib.request.urlopen(request, timeout=10) as resp:
                return resp.status
        except urllib.error.HTTPError as exc:
            return exc.code

    def test_token_required_when_configured(self):
        self.assertEqual(self._get("/api/health"), 401)
        self.assertEqual(self._get("/api/health", {"Authorization": "Bearer s3cret"}), 200)
        self.assertEqual(self._get("/api/health", {"X-API-Token": "s3cret"}), 200)
        self.assertEqual(self._get("/api/health?token=s3cret"), 200)
        self.assertEqual(self._get("/"), 200, "الواجهة نفسها مفتوحة، الحماية على الـ API")


if __name__ == "__main__":
    unittest.main()


class StorageHealthTest(unittest.TestCase):
    def test_health_reports_storage_backend(self):
        import threading, urllib.request, json as _json
        from app.main import build_server
        from .common import Harness
        h = Harness()
        app, httpd = build_server(h.settings, store=h.store, transport=h.transport,
                                  now_fn=h.clock.now, sleep_fn=lambda s: None,
                                  host="127.0.0.1", port=0)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=10) as r:
                data = _json.loads(r.read().decode())
            self.assertEqual(data["storage"]["backend"], "sqlite")
            self.assertTrue(data["storage"]["ok"])
        finally:
            httpd.shutdown()
            httpd.server_close()
            h.close()


class SwitchNoteTest(unittest.TestCase):
    def test_switch_reason_is_stored_and_returned(self):
        import threading, urllib.request, json as _json
        from app.main import build_server
        from .common import Harness
        from .fakes import err, ok_gemini, ok_openai
        h = Harness()
        h.transport.queue("groq", ok_openai("أهلاً"))
        h.transport.queue("groq", err(429, "tokens per day (TPD) limit exceeded"))
        h.transport.queue("gemini", ok_gemini("كمّلت من نفس المحادثة"))
        app, httpd = build_server(h.settings, store=h.store, transport=h.transport,
                                  now_fn=h.clock.now, sleep_fn=lambda s: None,
                                  host="127.0.0.1", port=0)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            def post(body):
                req = urllib.request.Request(f"http://127.0.0.1:{port}/api/chat",
                                             data=_json.dumps(body).encode(), method="POST",
                                             headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=10) as r:
                    return _json.loads(r.read().decode())
            r1 = post({"message": "اسمي محمد"})
            r2 = post({"message": "إيه اسمي؟", "session_id": r1["session_id"]})
            self.assertEqual(r2["provider"], "gemini")
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/sessions/{r1['session_id']}",
                                        timeout=10) as r:
                session = _json.loads(r.read().decode())
            last = session["messages"][-1]
            self.assertEqual(last["provider"], "gemini")
            note = _json.loads(last["note"])
            self.assertEqual(note["from"], "groq")
            self.assertEqual(note["kind"], "quota")
        finally:
            httpd.shutdown(); httpd.server_close(); h.close()
