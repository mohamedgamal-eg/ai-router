"""تشغيل حقيقي كامل: بيقوم الخادم على منفذ تجريبي، يعمل محادثة عبر HTTP،
ويتأكد إن الذاكرة موجودة. بدون إنترنت وبدون مفاتيح.

    python3 scripts/smoke.py
"""
from __future__ import annotations

import json
import sys
import threading
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import load_settings          # noqa: E402
from app.main import build_server             # noqa: E402
from app.store import Store                   # noqa: E402
from tests.fakes import FakeTransport, err, ok_gemini, ok_openai  # noqa: E402


def call(port: int, method: str, path: str, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def main() -> int:
    settings = load_settings(env={
        "AI_ROUTER_ORDER": "groq,gemini", "GROQ_API_KEY": "smoke", "GEMINI_API_KEY": "smoke",
        "TZ_NAME": "Africa/Cairo", "MAX_RETRIES": "0",
    })
    settings.db_path = ":memory:"
    from datetime import datetime
    now = lambda: datetime.now(tz=settings.zone)
    store = Store(":memory:", now)
    transport = FakeTransport()
    transport.queue("groq", ok_openai("أهلاً يا محمد"))
    transport.queue("groq", err(429, "tokens per day (TPD) limit exceeded"))
    transport.queue("gemini", ok_gemini("أنت محمد، وأنا المزود التاني"))

    app, httpd = build_server(settings, store=store, transport=transport,
                              now_fn=now, sleep_fn=lambda s: None,
                              host="127.0.0.1", port=0)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        code, health = call(port, "GET", "/api/health")
        print(f"GET /api/health -> {code} | جاهز: {health['usable_providers']}")
        code, r1 = call(port, "POST", "/api/chat", {"message": "اسمي محمد"})
        print(f"POST /api/chat -> {code} | المزود: {r1['provider']} | {r1['reply']}")
        code, r2 = call(port, "POST", "/api/chat",
                        {"message": "إيه اسمي؟", "session_id": r1["session_id"]})
        print(f"POST /api/chat -> {code} | المزود: {r2['provider']} | {r2['reply']}")
        print(f"   التبديل: {[f['provider'] + ':' + f['kind'] for f in r2['fallbacks']]}")
        code, session = call(port, "GET", f"/api/sessions/{r1['session_id']}")
        print(f"GET /api/sessions/... -> {code} | رسائل محفوظة: {len(session['messages'])}")
        ok = (r2["provider"] == "gemini" and len(session["messages"]) == 4)
        print("النتيجة:", "✔ الذاكرة اتحفظت والتبديل شغّال" if ok else "✘ فيه مشكلة")
        return 0 if ok else 1
    finally:
        httpd.shutdown()
        httpd.server_close()


if __name__ == "__main__":
    sys.exit(main())
