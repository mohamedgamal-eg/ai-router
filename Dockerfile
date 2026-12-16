# صورة صغيرة بدون أي مكتبات خارجية — كل حاجة من Python القياسي
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DB_PATH=/data/router.db \
    PORT=8080

# tzdata عشان التوقيت المحلي (إعادة تعيين الحصص عند منتصف الليل)
RUN apt-get update \
 && apt-get install -y --no-install-recommends tzdata \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY app ./app
COPY .env.example ./.env.example

RUN useradd -m -u 10001 router && mkdir -p /data && chown -R router:router /data /app
USER router

EXPOSE 8080
VOLUME ["/data"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python3 -c "import urllib.request,os;urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"8080\")}/api/version', timeout=4)"

CMD ["python3", "-m", "app.main"]
