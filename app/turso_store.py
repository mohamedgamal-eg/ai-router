"""مخزن Turso/libSQL بنفس واجهة Store — فالذاكرة تفضل موجودة بعد أي إعادة تشغيل.

الخادم المجاني (Render مثلًا) قرصه مؤقت، فقاعدة SQLite المحلية بتتمسح مع كل
إعادة تشغيل أو نوم. هنا كل تصريح SQL بيروح لـ Turso عبر HTTPS، فالبيانات
بتفضل في مكان ثابت، والكود نفسه ما بيتغيرش.
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Callable, Iterator, Optional, Sequence

from .libsql_http import ExecResult, LibsqlHttpClient, LibsqlError, split_statements
from .store import SCHEMA, Store


class _Cursor:
    """شكل مقارب لمؤشر sqlite3 عشان كود Store يشتغل زي ما هو."""

    def __init__(self, result: ExecResult):
        self._rows = result.rows
        self.rowcount = result.affected
        self.lastrowid = result.last_rowid

    def fetchone(self) -> Optional[dict[str, Any]]:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[dict[str, Any]]:
        return list(self._rows)

    def __iter__(self):
        return iter(self._rows)


class _Connection:
    """غلاف بيرجم كل تصريح لطلب HTTP واحد."""

    def __init__(self, client: LibsqlHttpClient):
        self._client = client

    def execute(self, sql: str, params: Sequence[Any] = ()) -> _Cursor:
        head = sql.lstrip()[:6].upper()
        if head.startswith("PRAGMA"):     # مش مدعومة على Turso، ومالهاش لازمة هناك
            return _Cursor(ExecResult())
        return _Cursor(self._client.execute(sql, params))

    def executescript(self, script: str) -> None:
        self._client.execute_many(split_statements(script))

    def commit(self) -> None:  # كل تصريح بيتكمّد لوحده
        return None

    def close(self) -> None:
        return None


class TursoStore(Store):
    def __init__(self, url: str, token: str, now_fn: Callable[[], datetime],
                 client: Optional[LibsqlHttpClient] = None):
        self.path = url
        self._now = now_fn
        self._lock = threading.RLock()
        self._memory_conn = None
        self._client = client or LibsqlHttpClient(url, token)
        with self._db() as conn:
            conn.executescript(SCHEMA)

    @contextmanager
    def _db(self) -> Iterator[_Connection]:
        with self._lock:
            yield _Connection(self._client)

    def close(self) -> None:
        return None

    def ping(self) -> bool:
        return self._client.health()
