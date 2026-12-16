"""سيرفر Turso وهمي بيحاكي /v2/pipeline فوق sqlite3 محلي.

الهدف: نتأكد إن طبقة التخزين بتتكلم بروتوكول libSQL HTTP صح، وإن الذاكرة
بتفضل موجودة لما العملية تبدأ من جديد — كل ده بدون حساب Turso ولا إنترنت.
"""
from __future__ import annotations

import base64
import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


def _cell(value: Any) -> dict[str, Any]:
    if value is None:
        return {"type": "null"}
    if isinstance(value, bool):
        return {"type": "integer", "value": "1" if value else "0"}
    if isinstance(value, int):
        return {"type": "integer", "value": str(value)}
    if isinstance(value, float):
        return {"type": "float", "value": repr(value)}
    if isinstance(value, (bytes, bytearray)):
        return {"type": "blob", "base64": base64.b64encode(bytes(value)).decode("ascii")}
    return {"type": "text", "value": str(value)}


def _arg(arg: dict[str, Any]) -> Any:
    kind = arg.get("type")
    if kind == "null":
        return None
    if kind == "integer":
        return int(arg.get("value"))
    if kind == "float":
        return float(arg.get("value"))
    if kind == "blob":
        return base64.b64decode(arg.get("base64") or "")
    return arg.get("value")


class FakeTurso:
    def __init__(self) -> None:
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        self.requests: list[dict[str, Any]] = []
        self.statements: list[str] = []
        self.auth_headers: list[str] = []
        handler = type("FakeTursoHandler", (_Handler,), {"fake": self})
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.db.close()

    # ---------- التنفيذ ----------
    def run_statement(self, sql: str, args: list[Any]) -> dict[str, Any]:
        self.statements.append(sql)
        cur = self.db.execute(sql, args)
        rows: list[list[dict[str, Any]]] = []
        cols: list[dict[str, Any]] = []
        if cur.description:
            cols = [{"name": d[0]} for d in cur.description]
            rows = [[_cell(v) for v in row] for row in cur.fetchall()]
        self.db.commit()
        affected = cur.rowcount if cur.rowcount is not None and cur.rowcount >= 0 else 0
        last_rowid = cur.lastrowid if sql.strip().upper().startswith("INSERT") else None
        return {
            "type": "ok",
            "response": {
                "type": "execute",
                "result": {
                    "cols": cols,
                    "rows": rows,
                    "affected_row_count": affected,
                    "last_insert_rowid": str(last_rowid) if last_rowid else None,
                },
            },
        }

    def handle_pipeline(self, payload: dict[str, Any]) -> dict[str, Any]:
        results = []
        with self.lock:
            for request in payload.get("requests") or []:
                if request.get("type") == "close":
                    results.append({"type": "ok", "response": {"type": "close"}})
                    continue
                stmt = request.get("stmt") or {}
                args = [_arg(a) for a in (stmt.get("args") or [])]
                try:
                    results.append(self.run_statement(stmt.get("sql") or "", args))
                except Exception as exc:  # نرجّع الخطأ زي السيرفر الحقيقي
                    results.append({"type": "error", "error": {"message": str(exc)}})
        return {"baton": None, "base_url": None, "results": results}


class _Handler(BaseHTTPRequestHandler):
    fake: FakeTurso = None  # type: ignore[assignment]
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        self.fake.auth_headers.append(self.headers.get("Authorization") or "")
        if not self.path.endswith("/v2/pipeline"):
            self._send(404, {"error": "not found"})
            return
        try:
            payload = json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            self._send(400, {"error": "bad json"})
            return
        self.fake.requests.append(payload)
        self._send(200, self.fake.handle_pipeline(payload))

    def _send(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
