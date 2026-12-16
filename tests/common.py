"""أدوات مشتركة للاختبارات: ساعة قابلة للتقديم + تهيئة كاملة للراوتر."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Optional

from app.config import load_settings
from app.router import Router
from app.store import Store

from .fakes import FakeTransport

BASE_ENV = {
    "AI_ROUTER_ORDER": "groq,gemini",
    "GROQ_API_KEY": "test-groq-key",
    "GEMINI_API_KEY": "test-gemini-key",
    "TZ_NAME": "Africa/Cairo",
    "MAX_RETRIES": "1",
    "RETRY_BASE_DELAY": "0",
    "RETRY_MAX_DELAY": "0",
    "BREAKER_THRESHOLD": "2",
    "BREAKER_COOLDOWN": "60",
    "BREAKER_AUTH_COOLDOWN": "3600",
    "RATE_LIMIT_COOLDOWN": "60",
    "REQUEST_TIMEOUT": "5",
}


class Clock:
    def __init__(self, start: Optional[datetime] = None, zone=None):
        self.t = start or datetime(2026, 12, 16, 20, 0, 0, tzinfo=zone)

    def now(self) -> datetime:
        return self.t

    def advance(self, seconds: float = 0, days: float = 0) -> None:
        self.t = self.t + timedelta(seconds=seconds, days=days)


class Harness:
    """راوتر جاهز مع نقل وهمي وساعة متحكم فيها."""

    def __init__(self, env: Optional[dict[str, Any]] = None, order: str = "groq,gemini"):
        merged = dict(BASE_ENV)
        merged["AI_ROUTER_ORDER"] = order
        if env:
            merged.update({k: str(v) for k, v in env.items()})
        self.settings = load_settings(env=merged)
        self.clock = Clock(zone=self.settings.zone)
        self.sleeps: list[float] = []
        self.store = Store(":memory:", self.clock.now)
        self.transport = FakeTransport()
        self.router = Router(self.settings, self.store, transport=self.transport,
                             now_fn=self.clock.now, sleep_fn=self.sleeps.append)

    def close(self) -> None:
        self.store.close()
