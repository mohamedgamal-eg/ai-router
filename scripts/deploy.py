#!/usr/bin/env python3
"""نشر AI Router مجانًا: GitHub (الكود) + Turso (الذاكرة) + Render (السيرفر).

كل الخطوات عبر APIs رسمية — مفيش أي خطوة يدوية في المتصفح.

التوكنات المطلوبة (كلها من حسابات مجانية بدون كارت):
  GITHUB_TOKEN     توكن GitHub بصلاحية repo (fine-grained: Contents + Administration)
  TURSO_TOKEN      توكن Turso Platform API (turso auth api-tokens mint)
  RENDER_API_KEY   مفتاح Render API (Account Settings → API Keys)

الاستخدام:
  python3 scripts/deploy.py --dry-run          # يعرض الخطة بدون أي تنفيذ
  GITHUB_TOKEN=... TURSO_TOKEN=... RENDER_API_KEY=... python3 scripts/deploy.py
"""
from __future__ import annotations

import argparse
import json
import os
import random
import string
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parent.parent
GH_API = "https://api.github.com"
TURSO_API = "https://api.turso.tech/v1"
RENDER_API = "https://api.render.com/v1"


# ------------------------------------------------------------------ HTTP
def http(method: str, url: str, token: Optional[str] = None,
         payload: Optional[dict] = None, accept: str = "application/json") -> Any:
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Accept": accept, "User-Agent": "ai-router-deploy/1.0"}
    if payload is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:500]
        raise SystemExit(f"فشل {method} {url}\n  HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise SystemExit(f"مش قادر أوصل {url}: {exc.reason}") from exc


def log(step: str, msg: str = "") -> None:
    print(f"[{step}] {msg}".rstrip(), flush=True)


# ------------------------------------------------------------------ GitHub
def github_user(token: str) -> str:
    return http("GET", f"{GH_API}/user", token)["login"]


def github_repo(token: str, owner: str, name: str) -> str:
    """ينشئ ريبو عام (أو يرجّع الموجود) ويرجّع رابط clone."""
    try:
        repo = http("POST", f"{GH_API}/user/repos", token,
                    {"name": name, "private": False,
                     "description": "AI Router — failover between AI providers with shared memory"})
        log("github", f"اتعمل ريبو جديد: {repo['html_url']}")
    except SystemExit:
        repo = http("GET", f"{GH_API}/repos/{owner}/{name}", token)
        log("github", f"الريبو موجود بالفعل: {repo['html_url']}")
    return repo["clone_url"]


def git_push(token: str, owner: str, name: str, clone_url: str) -> None:
    remote = clone_url.replace("https://", f"https://x-access-token:{token}@")

    def run(*args: str) -> None:
        proc = subprocess.run(args, cwd=ROOT, capture_output=True, text=True)
        if proc.returncode != 0:
            raise SystemExit(f"فشل الأمر: {' '.join(args)}\n{proc.stderr.strip()[:600]}")
    if not (ROOT / ".git").exists():
        run("git", "init", "-q", "-b", "main")
    run("git", "add", "-A")
    # .env ما بيتحطش في git أبدًا
    run("git", "-c", "user.email=deploy@ai-router.local",
        "-c", "user.name=AI Router", "commit", "-q", "-m", "AI Router: initial deploy")
    run("git", "remote", "remove", "origin") if _has_remote() else None
    run("git", "remote", "add", "origin", remote)
    run("git", "push", "-q", "-u", "origin", "HEAD:main", "--force")
    log("github", f"الكود اترفع: https://github.com/{owner}/{name}")


def _has_remote() -> bool:
    try:
        out = subprocess.run(("git", "remote"), cwd=ROOT, capture_output=True, text=True, check=True)
        return "origin" in out.stdout.split()
    except Exception:
        return False


# ------------------------------------------------------------------ Turso
def turso_org(token: str) -> str:
    data = http("GET", f"{TURSO_API}/organizations", token)
    orgs = data if isinstance(data, list) else data.get("organizations", [])
    if not orgs:
        raise SystemExit("مفيش أي organization في حساب Turso")
    org = orgs[0]
    slug = org.get("slug") or org.get("name")
    log("turso", f"الحساب: {slug}")
    return slug


def turso_database(token: str, org: str, name: str) -> tuple[str, str]:
    """يرجّع (database_url, auth_token). بينشئ القاعدة لو مش موجودة."""
    try:
        http("POST", f"{TURSO_API}/organizations/{org}/groups", token,
             {"name": "default", "location": "fra"})
        log("turso", "اتعملت مجموعة default في فرانكفورت")
    except SystemExit:
        pass  # المجموعة موجودة
    try:
        db = http("POST", f"{TURSO_API}/organizations/{org}/databases", token,
                  {"name": name, "group": "default"})
        host = db["database"]["Hostname"]
        log("turso", f"اتعملت قاعدة: {name} ({host})")
    except SystemExit:
        db = http("GET", f"{TURSO_API}/organizations/{org}/databases/{name}", token)
        host = db["database"]["Hostname"]
        log("turso", f"القاعدة موجودة: {host}")
    tok = http("POST", f"{TURSO_API}/organizations/{org}/databases/{name}"
                       f"/auth/tokens?expiration=never&authorization=full-access", token)
    return f"libsql://{host}", tok["jwt"]


def turso_verify(url: str, token: str) -> None:
    """اختبار حقيقي: جداول + كتابة + قراءة على قاعدة Turso الحقيقية."""
    sys.path.insert(0, str(ROOT))
    from app.libsql_http import LibsqlHttpClient
    client = LibsqlHttpClient(url, token)
    client.execute_many([
        "CREATE TABLE IF NOT EXISTS deploy_check (id INTEGER PRIMARY KEY, note TEXT)",
    ])
    client.execute("INSERT INTO deploy_check(note) VALUES (?)", ("نشر ناجح",))
    rows = client.execute("SELECT note FROM deploy_check ORDER BY id DESC LIMIT 1").rows
    ok = bool(rows) and rows[0].get("note") == "نشر ناجح"
    log("turso", "اختبار قراءة/كتابة على القاعدة الحقيقية: " + ("✔ نجح" if ok else "✘ فشل"))
    if not ok:
        raise SystemExit("قاعدة Turso مش بترد صح")


# ------------------------------------------------------------------ Render
def render_owner(token: str) -> str:
    data = http("GET", f"{RENDER_API}/owners?limit=1", token)
    owners = data if isinstance(data, list) else []
    if not owners:
        raise SystemExit("مفيش workspace في حساب Render")
    owner = owners[0].get("owner", owners[0])
    log("render", f"workspace: {owner.get('name')}")
    return owner["id"]


def render_create(token: str, owner: str, repo_url: str, env: dict[str, str]) -> dict:
    payload = {
        "type": "web_service",
        "name": "ai-router",
        "ownerId": owner,
        "repo": repo_url,
        "branch": "main",
        "autoDeployTrigger": "off",
        "envVars": [{"key": k, "value": v} for k, v in env.items()],
        "serviceDetails": {
            "plan": "free",
            "region": "frankfurt",
            "env": "python",
            "envSpecificDetails": {
                "buildCommand": "python3 -c 'import sys; print(sys.version)'",
                "startCommand": "python3 -m app.main",
            },
            "healthCheckPath": "/api/version",
        },
    }
    data = http("POST", f"{RENDER_API}/services", token, payload)
    service = data.get("service", data)
    log("render", f"الخدمة اتعملت: {service.get('id')}")
    return service


def render_wait(token: str, service_id: str, timeout_s: int = 600) -> str:
    deadline = time.time() + timeout_s
    last = ""
    while time.time() < deadline:
        svc = http("GET", f"{RENDER_API}/services/{service_id}", token)
        svc = svc.get("service", svc)
        status = svc.get("suspended", "")
        details = svc.get("serviceDetails", {}) or {}
        url = details.get("url") or f"https://{svc.get('slug')}.onrender.com"
        state = (svc.get("deployStatus") or status or "unknown")
        if state != last:
            log("render", f"الحالة: {state}")
            last = state
        if state in ("live", "live_not_started"):
            return url
        if state in ("build_failed", "canceled", "deactivated"):
            raise SystemExit(f"النشر فشل: {state}")
        time.sleep(10)
    raise SystemExit("النشر خد وقت أطول من المتوقع — راجع لوحة Render")


def wait_http(url: str, timeout_s: int = 180) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url.rstrip("/") + "/api/version", timeout=20) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(8)
    return False


# ------------------------------------------------------------------ main
def random_token(n: int = 32) -> str:
    return "".join(random.choice(string.ascii_letters + string.digits) for _ in range(n))


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="نشر AI Router على GitHub + Turso + Render")
    ap.add_argument("--dry-run", action="store_true", help="اعرض الخطة بدون تنفيذ")
    ap.add_argument("--repo", default="ai-router")
    ap.add_argument("--db", default="ai-router")
    ap.add_argument("--skip-push", action="store_true", help="الريبو فيه الكود بالفعل")
    ap.add_argument("--skip-render", action="store_true", help="اعمل GitHub وTurso بس (النشر يدوي)")
    args = ap.parse_args(argv)

    gh = os.environ.get("GITHUB_TOKEN", "").strip()
    tu = os.environ.get("TURSO_TOKEN", "").strip()
    rd = os.environ.get("RENDER_API_KEY", "").strip()

    if args.dry_run:
        log("خطة", "1) GitHub: إنشاء ريبو عام + رفع الكود (GITHUB_TOKEN)")
        log("خطة", "2) Turso: إنشاء قاعدة ai-router + توكن + اختبار كتابة/قراءة (TURSO_TOKEN)")
        log("خطة", "3) Render: خدمة Python مجانية بمنفذ تلقائي + متغيرات البيئة (RENDER_API_KEY)")
        log("خطة", "4) انتظار النشر ثم طباعة الرابط واختبار /api/version")
        log("خطة", f"التوكنات الموجودة: github={'✔' if gh else '✘'} "
                   f"turso={'✔' if tu else '✘'} render={'✔' if rd else '✘'}")
        return 0

    need = [("GITHUB_TOKEN", gh), ("TURSO_TOKEN", tu)]
    if not args.skip_render:
        need.append(("RENDER_API_KEY", rd))
    missing = [n for n, v in need if not v]
    if missing:
        raise SystemExit("ناقص توكنات: " + ", ".join(missing))

    owner = github_user(gh)
    clone_url = github_repo(gh, owner, args.repo)
    if not args.skip_push:
        git_push(gh, owner, args.repo, clone_url)

    org = turso_org(tu)
    db_url, db_token = turso_database(tu, org, args.db)
    turso_verify(db_url, db_token)

    env = {
        "AI_ROUTER_ORDER": "groq,gemini,demo",
        "TZ_NAME": "Africa/Cairo",
        "TURSO_DATABASE_URL": db_url,
        "TURSO_AUTH_TOKEN": db_token,
        "API_TOKEN": random_token(),
        "PYTHON_VERSION": "3.12.6",
    }
    for key in ("GROQ_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "OPENROUTER_MODEL"):
        if os.environ.get(key):
            env[key] = os.environ[key]

    if args.skip_render:
        log("تم", f"الريبو: https://github.com/{owner}/{args.repo}")
        log("تم", f"TURSO_DATABASE_URL={db_url}")
        log("تم", f"TURSO_AUTH_TOKEN={db_token}")
        return 0

    owner_id = render_owner(rd)
    service = render_create(rd, owner_id, clone_url, env)
    url = render_wait(rd, service["id"])
    live = wait_http(url)
    log("تم", f"الموقع: {url}")
    log("تم", "فحص /api/version: " + ("✔ شغّال" if live else "لسه بيقوم — جرّب بعد دقيقة"))
    log("تم", f"التوكن اللي بيحمي الـ API: {env['API_TOKEN']}  (احفظه في الـ vault)")
    return 0 if live else 1


if __name__ == "__main__":
    sys.exit(main())
