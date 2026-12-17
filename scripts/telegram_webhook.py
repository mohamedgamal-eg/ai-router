"""ضبط ويب هوك تيليجرام على نفس خادم Render.

الاستخدام:
  python -m scripts.telegram_webhook set  --base-url https://ai-router-l2qd.onrender.com
  python -m scripts.telegram_webhook info
  python -m scripts.telegram_webhook delete

المتغيرات المطلوبة في البيئة:
  TELEGRAM_BOT_TOKEN        توكن البوت من BotFather
  TELEGRAM_WEBHOOK_SECRET   نفس السكرت اللي في إعدادات الخادم
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.parse
import urllib.request

API = "https://api.telegram.org"


def call(token: str, method: str, payload: dict | None = None) -> dict:
    url = f"{API}/bot{token}/{method}"
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="إدارة ويب هوك بوت تيليجرام")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_set = sub.add_parser("set", help="تسجيل الويب هوك")
    p_set.add_argument("--base-url", required=True, help="مثال: https://ai-router-l2qd.onrender.com")
    sub.add_parser("info", help="عرض حالة الويب هوك")
    sub.add_parser("delete", help="إلغاء الويب هوك")
    args = parser.parse_args(argv)

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    secret = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "").strip()
    if not token:
        print("TELEGRAM_BOT_TOKEN مش موجود في البيئة", file=sys.stderr)
        return 2

    if args.cmd == "set":
        if not secret:
            print("TELEGRAM_WEBHOOK_SECRET مش موجود في البيئة", file=sys.stderr)
            return 2
        base = args.base_url.rstrip("/")
        payload = {
            "url": f"{base}/hook/{urllib.parse.quote(secret, safe='')}",
            "secret_token": secret,
            "allowed_updates": ["message"],
            "drop_pending_updates": True,
        }
        result = call(token, "setWebhook", payload)
        print(json.dumps({"ok": result.get("ok"), "description": result.get("description")},
                         ensure_ascii=False))
        return 0 if result.get("ok") else 1

    if args.cmd == "info":
        result = call(token, "getWebhookInfo")
        info = result.get("result") or {}
        print(json.dumps({"ok": result.get("ok"), "url": info.get("url"),
                          "pending_update_count": info.get("pending_update_count"),
                          "last_error_message": info.get("last_error_message")},
                         ensure_ascii=False))
        return 0 if result.get("ok") else 1

    result = call(token, "deleteWebhook", {"drop_pending_updates": True})
    print(json.dumps({"ok": result.get("ok")}, ensure_ascii=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
