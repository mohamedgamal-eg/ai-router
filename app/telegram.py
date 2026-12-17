"""تكامل بوت تيليجرام: webhook سرّي يستخدم نفس الراوتر ونفس ذاكرة المحادثات."""
from __future__ import annotations

import hmac
from typing import Any, Iterable, Optional

from .providers import Transport
from .router import Router

TG_API = "https://api.telegram.org"
MAX_MESSAGE = 3800  # حد تيليجرام 4096 حرف — بنسيب هامش

WELCOME = ("أهلاً يا محمد 👋\n"
           "أنا نفس AI Router: بكلّمك من تيليجرام، ونفس المحادثة والذاكرة اللي على الموقع.\n"
           "اكتب أي حاجة وهرد عليك من أول مزوّد متاح.")


def session_id_for(chat_id: Any) -> str:
    """محادثة واحدة ثابتة لكل شات — عشان الذاكرة تفضل مع نفس الشخص."""
    return "tg-" + str(chat_id)


def split_text(text: str, size: int = MAX_MESSAGE) -> list[str]:
    """تقسيم الرد الطويل لرسايل تيليجرام المسموحة."""
    text = (text or "").strip()
    if not text:
        return []
    out: list[str] = []
    while len(text) > size:
        cut = text.rfind("\n", 0, size)
        if cut <= 0:
            cut = size
        out.append(text[:cut])
        text = text[cut:].lstrip("\n")
    if text:
        out.append(text)
    return out


class TelegramBot:
    """يستقبل تحديث تيليجرام، يمرّره على الراوتر، ويرد على نفس الشات."""

    def __init__(self, token: str, secret: str, allowed_chats: Iterable[Any],
                 router: Router, transport: Transport, timeout: float = 30.0):
        self.token = token
        self.secret = secret
        self.allowed = {int(str(c).strip()) for c in allowed_chats if str(c).strip()}
        self.router = router
        self.transport = transport
        self.timeout = timeout

    # ---------- التحقق ----------
    def secret_ok(self, path_secret: Optional[str], header_secret: Optional[str] = None) -> bool:
        """المسار لازم يطابق السكرت، ولو تيليجرام بعت هيدر السكرت لازم يطابقه هو كمان."""
        if not self.secret:
            return False
        ok = hmac.compare_digest(str(path_secret or ""), str(self.secret))
        if header_secret is not None:
            ok = ok and hmac.compare_digest(str(header_secret), str(self.secret))
        return ok

    def chat_allowed(self, chat_id: Any) -> bool:
        try:
            return int(str(chat_id).strip()) in self.allowed
        except (TypeError, ValueError):
            return False

    # ---------- الإرسال ----------
    def send(self, chat_id: Any, text: str) -> list[int]:
        statuses: list[int] = []
        for part in split_text(text):
            resp = self.transport.post(
                f"{TG_API}/bot{self.token}/sendMessage",
                {"Content-Type": "application/json"},
                {"chat_id": chat_id, "text": part, "disable_web_page_preview": True},
                self.timeout,
            )
            statuses.append(int(getattr(resp, "status", 0) or 0))
        return statuses

    # ---------- المعالجة ----------
    def handle_update(self, update: Optional[dict[str, Any]]) -> dict[str, Any]:
        message = (update or {}).get("message") or {}
        chat = message.get("chat") or {}
        chat_id = chat.get("id")
        text = (message.get("text") or "").strip()

        if not self.chat_allowed(chat_id):
            # شات غريب: بنتجاهله تمامًا ومش بنرد عليه
            return {"ok": True, "ignored": "chat_not_allowed"}

        if not text:
            self.send(chat_id, "بفهم الرسايل النصية بس يا محمد.")
            return {"ok": True, "ignored": "empty_text"}

        if text.split()[0].lower().startswith("/start"):
            self.send(chat_id, WELCOME)
            return {"ok": True, "command": "start"}

        try:
            result = self.router.chat(text, session_id=session_id_for(chat_id))
        except Exception as exc:  # كل المزودين فشلوا
            self.send(chat_id, "كل المزودين رفضوا الطلب دلوقتي. جرّب تاني بعد شوية.")
            return {"ok": False, "error": str(exc)[:200]}

        statuses = self.send(chat_id, result.reply)
        return {"ok": True, "provider": result.provider, "model": result.model,
                "session_id": result.session_id, "sent": statuses}
