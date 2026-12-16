"""Circuit breaker: يمنعنا من ضرب مزود فاشل كل طلب."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Callable, Optional

from .config import Settings
from .store import Store

CLOSED = "closed"
OPEN = "open"
HALF_OPEN = "half_open"


class Breaker:
    def __init__(self, store: Store, settings: Settings, now_fn: Callable[[], datetime]):
        self.store = store
        self.settings = settings
        self._now = now_fn

    def _parse(self, value: Optional[str]) -> Optional[datetime]:
        if not value:
            return None
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None

    def snapshot(self, provider: str) -> dict[str, Any]:
        row = self.store.breaker(provider)
        return {
            "provider": provider,
            "state": row["state"],
            "failures": int(row["failures"] or 0),
            "opened_at": row["opened_at"],
            "next_probe": row["next_probe"],
            "last_error": row["last_error"],
        }

    def allow(self, provider: str) -> bool:
        """هل نسمح بمحاولة الآن؟ يفتح نصف-مفتوح بعد انتهاء مدة التهدئة."""
        row = self.store.breaker(provider)
        state = row["state"]
        now = self._now()
        if state == CLOSED:
            return True
        if state == OPEN:
            probe_at = self._parse(row["next_probe"])
            if probe_at and now >= probe_at:
                # نسمح بمحاولة واحدة للتجربة
                self.store.breaker_save(provider, HALF_OPEN, int(row["failures"] or 0),
                                        row["opened_at"], row["next_probe"], row["last_error"])
                self.store.event("breaker_half_open", provider, None, {"probe": True})
                return True
            return False
        # half_open: نسمح بمحاولة الاستكشاف
        return True

    def success(self, provider: str) -> None:
        row = self.store.breaker(provider)
        if row["state"] != CLOSED or int(row["failures"] or 0) > 0:
            self.store.event("breaker_closed", provider, None, {"from": row["state"]})
        self.store.breaker_save(provider, CLOSED, 0, None, None, None)

    def failure(self, provider: str, kind: str, message: str) -> str:
        """تسجيل فشل؛ قد يفتح القاطع. يرجّع الحالة الجديدة."""
        row = self.store.breaker(provider)
        failures = int(row["failures"] or 0) + 1
        now = self._now()
        open_now = False
        cooldown = self.settings.breaker_cooldown
        if kind == "auth":
            open_now = True
            cooldown = self.settings.breaker_auth_cooldown
        elif row["state"] == HALF_OPEN:
            open_now = True
            cooldown = max(cooldown, self.settings.breaker_cooldown * 2)
        elif failures >= self.settings.breaker_threshold:
            open_now = True

        if open_now:
            next_probe = (now + timedelta(seconds=cooldown)).isoformat()
            self.store.breaker_save(provider, OPEN, failures, now.isoformat(), next_probe, message[:300])
            self.store.event("breaker_opened", provider, None,
                             {"kind": kind, "failures": failures, "cooldown_s": cooldown})
            return OPEN
        self.store.breaker_save(provider, row["state"] if row["state"] != OPEN else OPEN,
                                failures, row["opened_at"], row["next_probe"], message[:300])
        return row["state"]

    def cooldown(self, provider: str, seconds: Optional[float], reason: str) -> None:
        """تهدئة قصيرة بعد 429 بدون فتح القاطع (المزود سليم، بس مشغول)."""
        row = self.store.breaker(provider)
        secs = seconds if seconds and seconds > 0 else self.settings.rate_limit_cooldown
        secs = min(secs, 900.0)
        now = self._now()
        self.store.breaker_save(
            provider,
            OPEN if row["state"] == OPEN else CLOSED,
            int(row["failures"] or 0),
            row["opened_at"],
            (now + timedelta(seconds=secs)).isoformat(),
            reason[:300],
        )
        self.store.event("rate_limited", provider, None, {"cooldown_s": secs, "reason": reason[:200]})

    def reset(self, provider: Optional[str] = None) -> None:
        for name in ([provider] if provider else list(self.settings.providers)):
            self.store.breaker_save(name, CLOSED, 0, None, None, None)
