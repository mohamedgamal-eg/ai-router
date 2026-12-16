"""أخطاء المزودين وتصنيفها."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

# أنواع الأخطاء التي يتعامل معها الراوتر
KINDS = (
    "rate_limit",   # 429 مؤقت: نعيد المحاولة ثم ننتقل
    "quota",        # نفاد الحد اليومي/الرصيد: نوقف المزود لبقية اليوم
    "auth",         # مفتاح غلط أو صلاحية: نفتح القاطع مدة طويلة
    "bad_request",  # طلبنا نفسه فيه مشكلة: لا نعيد المحاولة
    "blocked",      # المزود رفض المحتوى (فلتر أمان)
    "server",       # 5xx
    "timeout",
    "network",
    "misconfigured",  # لا يوجد مفتاح أو موديل
)

RETRYABLE = {"rate_limit", "server", "timeout", "network"}


@dataclass
class ProviderError(Exception):
    provider: str
    kind: str
    message: str
    status: Optional[int] = None
    retry_after: Optional[float] = None
    body: Optional[str] = None
    meta: dict[str, Any] = field(default_factory=dict)

    def __str__(self) -> str:  # pragma: no cover - للعرض فقط
        return f"[{self.provider}] {self.kind}: {self.message}"

    @property
    def retryable(self) -> bool:
        return self.kind in RETRYABLE

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "kind": self.kind,
            "message": self.message,
            "status": self.status,
            "retry_after": self.retry_after,
        }


class AllProvidersFailed(Exception):
    """فشل كل المزودين في الطلب الواحد."""

    def __init__(self, attempts: list[dict[str, Any]]):
        self.attempts = attempts
        super().__init__("all providers failed")


def classify(status: Optional[int], body: str, provider: str, message: str = "") -> str:
    """تحويل رد المزود إلى نوع خطأ واحد."""
    low = (body or "").lower()
    text = f"{message} {low}"
    if status is None:
        return "network"
    if status == 402:
        return "quota"
    if status == 429:
        # نفاد الحصة اليومية ≠ حد في الدقيقة. اليومي معناه: نوقف المزود لبقية اليوم.
        daily_markers = (
            "per day",
            "perday",
            "per-day",
            "tpd",
            "rpd",
            "daily",
            "insufficient_quota",
            "billing",
            "credit balance",
            "exceeded your current quota",
            "free tier",
            "free_tier",
        )
        if any(m in text for m in daily_markers):
            return "quota"
        if "resource_exhausted" in text and "retrydelay" not in text:
            return "quota"
        return "rate_limit"
    if status in (401, 403):
        return "auth"
    if status == 404:
        return "bad_request"
    if status == 408:
        return "timeout"
    if status == 413:
        return "bad_request"
    if 400 <= status < 500:
        return "bad_request"
    if status >= 500:
        return "server"
    return "bad_request"
