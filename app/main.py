"""خادم REST API + الواجهة العربية (بدون أي مكتبات خارجية)."""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, unquote, urlparse

from . import __version__
from .config import Settings, load_settings, now_in
from .errors import AllProvidersFailed
from .providers import Transport
from .router import Router
from .store import Store, make_store
from .telegram import TelegramBot

STATIC_DIR = Path(__file__).parent / "static"
MAX_BODY = 256 * 1024


class RateLimiter:
    """حد بسيط لكل IP في الذاكرة — يحمي حصصك لو الرابط انتشر."""

    def __init__(self, per_hour: int):
        self.per_hour = per_hour
        self._hits: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def allow(self, ip: str, now: float) -> bool:
        if self.per_hour <= 0:
            return True
        with self._lock:
            window = self._hits.setdefault(ip, [])
            cutoff = now - 3600
            window[:] = [t for t in window if t > cutoff]
            if len(window) >= self.per_hour:
                return False
            window.append(now)
            return True


class App:
    """يحمل الإعدادات والمخزن والراوتر."""

    def __init__(self, settings: Settings, store: Store, transport: Optional[Transport] = None,
                 now_fn: Optional[Callable] = None, sleep_fn: Optional[Callable] = None):
        self.settings = settings
        self.store = store
        self.now_fn = now_fn or (lambda: now_in(settings))
        self.router = Router(settings, store, transport=transport,
                             now_fn=self.now_fn, sleep_fn=sleep_fn)
        self.started_at = self.now_fn().isoformat()
        self.limiter = RateLimiter(settings.rate_limit_per_hour)
        self.telegram: Optional[TelegramBot] = None
        if settings.telegram_token and settings.telegram_secret and settings.telegram_chats:
            self.telegram = TelegramBot(
                token=settings.telegram_token,
                secret=settings.telegram_secret,
                allowed_chats=settings.telegram_chats,
                router=self.router,
                transport=self.router.transport,
                timeout=settings.request_timeout,
            )

    # ---------- بيانات ----------
    def storage_health(self) -> dict[str, Any]:
        """فين الذاكرة دلوقتي، وهل قاعدة البيانات مردودة."""
        backend = "turso" if hasattr(self.store, "ping") else "sqlite"
        info: dict[str, Any] = {"backend": backend}
        if backend == "turso":
            try:
                info["ok"] = bool(self.store.ping())
            except Exception as exc:  # قاعدة البيانات مش رادة
                info["ok"] = False
                info["error"] = str(exc)[:200]
        else:
            info["ok"] = True
        return info

    def providers_payload(self) -> dict[str, Any]:
        names = list(self.settings.order) + [n for n in self.settings.providers
                                            if n not in self.settings.order and n != "demo"]
        return {
            "order": self.settings.order,
            "providers": [self.settings.providers[n].public() for n in names if n in self.settings.providers],
        }

    def quota_payload(self) -> dict[str, Any]:
        return {
            "day": self.router.quota.day(),
            "resets_at": self.router.quota.resets_at(),
            "providers": [self.router.provider_health(n)["quota"] for n in
                          list(self.settings.order) + [x for x in self.settings.providers
                                                       if x not in self.settings.order and x != "demo"]],
        }


class Handler(BaseHTTPRequestHandler):
    app: App = None  # type: ignore[assignment]
    server_version = f"ai-router/{__version__}"
    protocol_version = "HTTP/1.1"

    # ---------- أدوات ----------
    def log_message(self, fmt: str, *args: Any) -> None:  # هدوء في الطرفية
        sys.stderr.write("[%s] %s\n" % (self.log_date_time_string(), fmt % args))

    def _cors(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-API-Token")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")

    def _json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    def _error(self, status: int, code: str, message: str, **extra: Any) -> None:
        self._json(status, {"error": {"code": code, "message": message, **extra}})

    def _body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > MAX_BODY:
            raise ValueError("body too large")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"invalid json: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError("json body must be an object")
        return data

    def _authorized(self, query: dict[str, list[str]]) -> bool:
        token = self.app.settings.api_token
        if not token:
            return True
        header = self.headers.get("Authorization") or ""
        if header.lower().startswith("bearer ") and header[7:].strip() == token:
            return True
        if (self.headers.get("X-API-Token") or "") == token:
            return True
        return token in (query.get("token") or [])

    def _static(self, path: str) -> None:
        rel = path.lstrip("/")
        if rel in ("", "/"):
            rel = "index.html"
        target = (STATIC_DIR / rel).resolve()
        if not str(target).startswith(str(STATIC_DIR.resolve())) or not target.is_file():
            self._error(404, "not_found", "الصفحة غير موجودة")
            return
        data = target.read_bytes()
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self._cors()
        self.end_headers()
        self.wfile.write(data)

    # ---------- الطرق ----------
    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        query = parse_qs(parsed.query)

        if not path.startswith("/api/"):
            self._static(path)
            return
        if not self._authorized(query):
            self._error(401, "unauthorized", "توكن غير صحيح")
            return

        app = self.app
        try:
            if path == "/api/version":
                self._json(200, {"name": "ai-router", "version": __version__,
                                 "started_at": app.started_at, "tz": app.settings.tz})
            elif path == "/api/health":
                payload = app.router.health()
                payload["storage"] = app.storage_health()
                self._json(200, payload)
            elif path == "/api/providers":
                self._json(200, app.providers_payload())
            elif path == "/api/quota":
                self._json(200, app.quota_payload())
            elif path == "/api/sessions":
                self._json(200, {"sessions": app.store.list_sessions()})
            elif path.startswith("/api/sessions/"):
                sid = path[len("/api/sessions/"):]
                session = app.store.get_session(sid)
                if not session:
                    self._error(404, "not_found", "المحادثة غير موجودة")
                    return
                self._json(200, {"session": session, "messages": app.store.messages(sid)})
            elif path == "/api/events":
                self._json(200, {"events": app.store.events(int((query.get("limit") or ["50"])[0]))})
            else:
                self._error(404, "not_found", "مسار غير معروف")
        except Exception as exc:  # pragma: no cover
            self._error(500, "server_error", str(exc))

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        query = parse_qs(parsed.query)
        if path.startswith("/hook/"):
            self._telegram(path)
            return
        if not self._authorized(query):
            self._error(401, "unauthorized", "توكن غير صحيح")
            return
        app = self.app
        try:
            body = self._body()
        except ValueError as exc:
            self._error(400, "bad_json", str(exc))
            return
        try:
            self._route_post(app, path, body)
        except Exception as exc:  # لا نقفل الاتصال أبدًا بدون رد
            self.log_message("unhandled error on %s: %s", path, exc)
            self._error(500, "server_error", str(exc))

    def _telegram(self, path: str) -> None:
        """مسار ويب هوك تيليجرام: سرّي، ومقبول من شات واحد بس."""
        bot = self.app.telegram
        if bot is None:
            self._error(404, "not_found", "الصفحة غير موجودة")
            return
        given = path[len("/hook/"):].strip("/")
        header = self.headers.get("X-Telegram-Bot-Api-Secret-Token")
        if not bot.secret_ok(given, header):
            self._error(404, "not_found", "الصفحة غير موجودة")
            return
        try:
            body = self._body()
        except ValueError:
            self._json(200, {"ok": True})
            return
        try:
            result = bot.handle_update(body)
        except Exception as exc:  # مانقفلش الاتصال ولا نخلي تيليجرام يعيد بلا نهاية
            self.log_message("telegram error: %s", exc)
            result = {"ok": False, "error": str(exc)[:200]}
        payload = {k: v for k, v in result.items() if k != "ok"}
        self._json(200, {"ok": True, **payload})

    def _route_post(self, app: "App", path: str, body: dict[str, Any]) -> None:
        if path == "/api/chat":
            ip = (self.headers.get("X-Forwarded-For") or self.client_address[0] or "").split(",")[0].strip()
            if not app.limiter.allow(ip, time.time()):
                self._json(429, {"error": {"code": "rate_limited",
                                           "message": "بعثت رسائل كتير في وقت قصير — استنى شوية"}})
                return
            message = str(body.get("message") or "").strip()
            if not message:
                self._error(400, "empty_message", "اكتب رسالة الأول")
                return
            session_id = body.get("session_id") or None
            provider = body.get("provider") or None
            try:
                result = app.router.chat(message, session_id=session_id,
                                         preferred_provider=provider)
            except AllProvidersFailed as exc:
                self._json(503, {"error": {"code": "all_providers_failed",
                                           "message": "كل المزودين فشلوا في الطلب ده",
                                           "attempts": exc.attempts}})
                return
            except ValueError as exc:
                self._error(400, "bad_request", str(exc))
                return
            self._json(200, result.to_dict())
        elif path == "/api/sessions":
            session = app.store.create_session(title=body.get("title"))
            self._json(201, {"session": session})
        elif path == "/api/breakers/reset":
            name = body.get("provider") or None
            app.router.breaker.reset(name)
            self._json(200, {"reset": name or "all"})
        else:
            self._error(404, "not_found", "مسار غير معروف")
        return

    def do_DELETE(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        if not self._authorized(parse_qs(parsed.query)):
            self._error(401, "unauthorized", "توكن غير صحيح")
            return
        if path.startswith("/api/sessions/"):
            sid = path[len("/api/sessions/"):]
            ok = self.app.store.delete_session(sid)
            self._json(200 if ok else 404, {"deleted": ok, "session_id": sid})
        else:
            self._error(404, "not_found", "مسار غير معروف")


def build_server(settings: Settings, store: Optional[Store] = None,
                 transport: Optional[Transport] = None,
                 now_fn: Optional[Callable] = None,
                 sleep_fn: Optional[Callable] = None,
                 host: Optional[str] = None, port: Optional[int] = None) -> tuple[App, ThreadingHTTPServer]:
    store = store or make_store(settings, now_fn or (lambda: now_in(settings)))
    app = App(settings, store, transport=transport, now_fn=now_fn, sleep_fn=sleep_fn)
    handler = type("BoundHandler", (Handler,), {"app": app})
    httpd = ThreadingHTTPServer((host or settings.host, settings.port if port is None else port), handler)
    httpd.daemon_threads = True
    return app, httpd


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="AI Router — تبديل تلقائي بين مزودي الذكاء الاصطناعي")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--db", default=None)
    parser.add_argument("--order", default=None, help="ترتيب المزودين، مثل: groq,gemini,ollama")
    parser.add_argument("--demo", action="store_true", help="تشغيل الوضع التجريبي بدون أي مفاتيح")
    parser.add_argument("--env", default=".env", help="مسار ملف .env")
    args = parser.parse_args(argv)

    settings = load_settings(dotenv=args.env)
    if args.db:
        settings.db_path = args.db
    if args.order:
        settings.order = [p.strip() for p in args.order.split(",") if p.strip()]
    if args.demo:
        settings.order = ["demo"]

    if not settings.order:
        print("لا يوجد أي مزود في AI_ROUTER_ORDER — راجع .env", file=sys.stderr)
        return 2

    store = make_store(settings, lambda: now_in(settings))
    app, httpd = build_server(settings, store=store, host=args.host, port=args.port)
    host, port = httpd.server_address[0], httpd.server_address[1]
    ready = [p["name"] for p in app.router.health()["providers"] if p["configured"]]
    print(f"AI Router شغّال على http://{host}:{port}", flush=True)
    print(f"الترتيب: {', '.join(settings.order)}", flush=True)
    print(f"المخزن: {'Turso (ذاكرة ثابتة)' if getattr(store, 'ping', None) else 'SQLite محلي: ' + settings.db_path}", flush=True)
    print(f"مزودون جاهزون: {', '.join(ready) or 'لا يوجد — ضيف مفتاح في .env أو شغّل --demo'}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nإيقاف…", flush=True)
    finally:
        httpd.server_close()
        store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
