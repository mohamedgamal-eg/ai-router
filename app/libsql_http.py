"""عميل libSQL/Turso عبر HTTP — بدون أي مكتبة خارجية.

البروتوكول: POST {url}/v2/pipeline  بهيدر Authorization: Bearer <token>
كل قيمة بتروح بتايپ صريح، والرد بيرجع خلايا بتايپ برضه.
التوثيق: https://docs.turso.tech/sdk/http/reference
"""
from __future__ import annotations

import base64
import json
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional, Sequence


class LibsqlError(Exception):
    """خطأ راجع من قاعدة البيانات نفسها."""


@dataclass
class ExecResult:
    rows: list[dict[str, Any]] = field(default_factory=list)
    affected: int = 0
    last_rowid: Optional[int] = None


def _to_arg(value: Any) -> dict[str, Any]:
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


def _from_cell(cell: Any) -> Any:
    if not isinstance(cell, dict):
        return cell
    kind = cell.get("type")
    if kind == "null" or kind is None:
        return None
    if kind == "integer":
        try:
            return int(cell.get("value"))
        except (TypeError, ValueError):
            return None
    if kind == "float":
        try:
            return float(cell.get("value"))
        except (TypeError, ValueError):
            return None
    if kind == "blob":
        raw = cell.get("base64") or ""
        try:
            return base64.b64decode(raw)
        except Exception:  # pragma: no cover
            return None
    return cell.get("value")


def split_statements(script: str) -> list[str]:
    """تقسيم سكربت SQL لتصريحات منفصلة (بدون triggers أو BEGIN...END)."""
    out: list[str] = []
    buf: list[str] = []
    for line in script.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        buf.append(line)
        if stripped.endswith(";"):
            stmt = "\n".join(buf).strip().rstrip(";").strip()
            if stmt:
                out.append(stmt)
            buf = []
    tail = "\n".join(buf).strip().rstrip(";").strip()
    if tail:
        out.append(tail)
    return out


class LibsqlHttpClient:
    """عميل بسيط: تصريح واحد أو دفعة تصريحات في طلب واحد."""

    def __init__(self, url: str, token: str, timeout: float = 20.0):
        self.url = self._normalize(url)
        self.token = token
        self.timeout = timeout

    @staticmethod
    def _normalize(url: str) -> str:
        url = (url or "").strip()
        for prefix in ("libsql://", "turso://", "wss://", "https://"):
            if url.startswith(prefix):
                url = "https://" + url[len(prefix):]
                break
        if url.startswith("http://"):  # للاختبارات المحلية
            pass
        elif not url.startswith("https://"):
            url = "https://" + url
        url = url.rstrip("/")
        if not url.endswith("/v2/pipeline"):
            url = url + "/v2/pipeline"
        return url

    # ---------- النقل ----------
    def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.url, data=body, method="POST",
            headers={"Authorization": f"Bearer {self.token}",
                     "Content-Type": "application/json",
                     "Accept": "application/json",
                     "User-Agent": "ai-router/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:400]
            raise LibsqlError(f"HTTP {exc.code}: {detail}") from exc
        except (socket.timeout, TimeoutError) as exc:
            raise LibsqlError(f"timeout talking to database: {exc}") from exc
        except urllib.error.URLError as exc:
            raise LibsqlError(f"network error talking to database: {exc.reason}") from exc
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise LibsqlError(f"bad json from database: {raw[:200]}") from exc

    @staticmethod
    def _results(data: dict[str, Any]) -> list[dict[str, Any]]:
        results = data.get("results") or []
        for item in results:
            if isinstance(item, dict) and item.get("type") == "error":
                raise LibsqlError(str(item.get("error") or item))
        return [r for r in results if isinstance(r, dict)]

    # ---------- التنفيذ ----------
    def execute(self, sql: str, params: Sequence[Any] = ()) -> ExecResult:
        stmt: dict[str, Any] = {"sql": sql}
        if params:
            stmt["args"] = [_to_arg(p) for p in params]
        data = self._post({"requests": [{"type": "execute", "stmt": stmt}, {"type": "close"}]})
        results = self._results(data)
        if not results:
            return ExecResult()
        result = ((results[0].get("response") or {}).get("result")) or {}
        return self._to_exec_result(result)

    def execute_many(self, statements: Iterable[str]) -> None:
        """كل التصريحات في طلب واحد (أسرع بكتير لإنشاء الجداول)."""
        stmts = [s for s in statements if s.strip()]
        if not stmts:
            return
        requests = [{"type": "execute", "stmt": {"sql": s}} for s in stmts]
        requests.append({"type": "close"})
        self._results(self._post({"requests": requests}))

    @staticmethod
    def _to_exec_result(result: dict[str, Any]) -> ExecResult:
        cols = [c.get("name") for c in (result.get("cols") or []) if isinstance(c, dict)]
        rows: list[dict[str, Any]] = []
        for raw_row in result.get("rows") or []:
            values = [_from_cell(cell) for cell in raw_row]
            rows.append({name: values[i] for i, name in enumerate(cols) if i < len(values)})
        rowid = result.get("last_insert_rowid")
        try:
            last_rowid = int(rowid) if rowid is not None else None
        except (TypeError, ValueError):
            last_rowid = None
        return ExecResult(rows=rows, affected=int(result.get("affected_row_count") or 0),
                          last_rowid=last_rowid)

    def health(self) -> bool:
        try:
            self.execute("SELECT 1 AS ok")
            return True
        except LibsqlError:
            return False
