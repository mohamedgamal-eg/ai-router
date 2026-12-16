#!/data/data/com.termux/files/usr/bin/bash
# تشغيل AI Router على أندرويد من Termux — مجاني بالكامل وبدون كارت.
# الاستخدام:  bash deploy/termux-setup.sh
set -euo pipefail

echo "== تحديث الحزم =="
pkg update -y && pkg upgrade -y

echo "== تثبيت Python والتوقيت =="
pkg install -y python tzdata

echo "== تجهيز الإعدادات =="
cd "$(dirname "$0")/.."
if [ ! -f .env ]; then
  cp .env.example .env
  echo "اتعمل ملف .env — افتحه وحط مفاتيحك (أو سيب AI_ROUTER_ORDER=demo للتجربة)."
fi

echo "== منع أندرويد من إيقاف العملية =="
command -v termux-wake-lock >/dev/null && termux-wake-lock || true

echo "== تشغيل =="
echo "افتح من المتصفح: http://127.0.0.1:8080"
exec python3 -m app.main
