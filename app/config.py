"""إعدادات AI Router: تُقرأ من البيئة وملف .env — بدون أي مفاتيح حقيقية في الكود."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Dict, Mapping, Optional

try:  # Python 3.9+
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None  # type: ignore


def load_dotenv(path: str | Path = ".env") -> None:
    """تحميل ملف .env البسيط (KEY=VALUE) بدون أي مكتبات خارجية."""
    p = Path(path)
    if not p.exists():
        return
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        # ما هو موجود فعلاً في البيئة يفوز على الملف
        os.environ.setdefault(key, value)


@dataclass(frozen=True)
class ProviderSpec:
    """الوصف الافتراضي لكل مزود معروف."""
    name: str
    label: str
    kind: str            # "openai" (متوافق مع OpenAI) أو "gemini" أو "local"
    base_url: str
    model: str
    key_env: str
    needs_key: bool = True
    needs_enable: bool = False   # لازم تفعّله صريحًا (زي Ollama المحلي)
    notes: str = ""


SPECS: Dict[str, ProviderSpec] = {
    "groq": ProviderSpec(
        name="groq",
        label="Groq",
        kind="openai",
        base_url="https://api.groq.com/openai/v1",
        model="qwen/qwen3.8-27b",
        key_env="GROQ_API_KEY",
        notes="مجاني بدون كارت — سريع جدًا",
    ),
    "gemini": ProviderSpec(
        name="gemini",
        label="Google Gemini",
        kind="gemini",
        base_url="https://generativelanguage.googleapis.com",
        model="gemini-2.5-flash",
        key_env="GEMINI_API_KEY",
        notes="مجاني بدون كارت من Google AI Studio",
    ),
    "openrouter": ProviderSpec(
        name="openrouter",
        label="OpenRouter",
        kind="openai",
        base_url="https://openrouter.ai/api/v1",
        model="z-ai/glm-5.3:free",
        key_env="OPENROUTER_API_KEY",
        notes="موديلات :free بدون كارت",
    ),
    "cohere": ProviderSpec(
        name="cohere",
        label="Cohere",
        kind="openai",
        base_url="https://api.cohere.ai/compatibility/v1",
        model="command-a-03-2025",
        key_env="COHERE_API_KEY",
        notes="مفتاح تجريبي مجاني بدون كارت",
    ),
    "cloudflare": ProviderSpec(
        name="cloudflare",
        label="Cloudflare Workers AI",
        kind="openai",
        base_url="https://api.cloudflare.com/client/v4/accounts/ACCOUNT_ID/ai/v1",
        model="@cf/meta/llama-3.3-70b-instruct-fp8-fast",
        key_env="CLOUDFLARE_API_TOKEN",
        notes="مجاني بدون كارت — ١٠ آلاف نيورون يوميًا",
    ),
    "mistral": ProviderSpec(
        name="mistral",
        label="Mistral",
        kind="openai",
        base_url="https://api.mistral.ai/v1",
        model="mistral-small-latest",
        key_env="MISTRAL_API_KEY",
        notes="طبقة تجريبية مجانية",
    ),
    "openai": ProviderSpec(
        name="openai",
        label="OpenAI (ChatGPT)",
        kind="openai",
        base_url="https://api.openai.com/v1",
        model="gpt-4o-mini",
        key_env="OPENAI_API_KEY",
        notes="مدفوع بالرصيد المسبق — لا توجد طبقة مجانية",
    ),
    "ollama": ProviderSpec(
        name="ollama",
        label="Ollama (محلي)",
        kind="openai",
        base_url="http://127.0.0.1:11434/v1",
        model="llama3.1",
        key_env="OLLAMA_API_KEY",
        needs_key=False,
        needs_enable=True,
        notes="يعمل على جهازك بدون إنترنت وبدون مفاتيح",
    ),
    "demo": ProviderSpec(
        name="demo",
        label="وضع تجريبي",
        kind="local",
        base_url="",
        model="demo-echo",
        key_env="",
        needs_key=False,
        notes="يرد محليًا بدون أي مفتاح — للتجربة فقط",
    ),
}

DEFAULT_ORDER = "groq,gemini,openrouter,mistral,ollama"

DEFAULT_SYSTEM_PROMPT = (
    "أنت مساعد ذكي مفيد. رد بالعربية بأسلوب واضح ومباشر، "
    "وإذا كان السؤال بالإنجليزية رد بالإنجليزية. كن مختصرًا بدون حشو."
)


def _get(env: Mapping[str, str], key: str, default: str) -> str:
    v = env.get(key)
    if v is None or v == "":
        return default
    return v


def _get_int(env: Mapping[str, str], key: str, default: int) -> int:
    try:
        return int(str(_get(env, key, str(default))).strip())
    except ValueError:
        return default


def _get_float(env: Mapping[str, str], key: str, default: float) -> float:
    try:
        return float(str(_get(env, key, str(default))).strip())
    except ValueError:
        return default


def _get_bool(env: Mapping[str, str], key: str, default: bool) -> bool:
    raw = str(_get(env, key, "1" if default else "0")).strip().lower()
    return raw in ("1", "true", "yes", "on", "نعم")


@dataclass
class ProviderConfig:
    name: str
    label: str
    kind: str
    base_url: str
    model: str
    api_key: str = ""
    needs_key: bool = True
    needs_enable: bool = False
    enabled: bool = True
    daily_requests: int = 0   # 0 = بدون سقف معروف
    daily_tokens: int = 0
    max_tokens: int = 0       # 0 = استخدم الإعداد العام
    extra_headers: Dict[str, str] = field(default_factory=dict)
    notes: str = ""

    @property
    def configured(self) -> bool:
        if self.kind == "local":
            return True
        if self.needs_enable and not self.enabled:
            return False
        if self.needs_key and not self.api_key:
            return False
        if self.kind == "openai" and not self.model:
            return False
        return bool(self.base_url and self.model)

    def missing_reason(self) -> Optional[str]:
        if self.kind == "local":
            return None
        if self.needs_enable and not self.enabled:
            return "disabled"
        if self.needs_key and not self.api_key:
            return "no_key"
        if not self.model:
            return "no_model"
        return None

    def public(self) -> dict:
        """بدون أي مفتاح — آمن للإرسال للواجهة."""
        return {
            "name": self.name,
            "label": self.label,
            "kind": self.kind,
            "model": self.model,
            "configured": self.configured,
            "missing": self.missing_reason(),
            "daily_requests": self.daily_requests,
            "notes": self.notes,
        }


def _get_int_list(env: Mapping[str, str], key: str) -> list[int]:
    raw = env.get(key, "") or ""
    out: list[int] = []
    for part in str(raw).replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            out.append(int(part))
        except ValueError:
            continue
    return out


def _provider_from_env(env: Mapping[str, str], spec: ProviderSpec) -> ProviderConfig:
    up = spec.name.upper()
    key = env.get(spec.key_env, "") if spec.key_env else ""
    headers: Dict[str, str] = {}
    if spec.name == "openrouter":
        # OpenRouter يطلب هذين الهيدرين اختياريًا لترتيب الطلبات
        headers["HTTP-Referer"] = _get(env, "OPENROUTER_SITE_URL", "http://localhost:8080")
        headers["X-Title"] = _get(env, "OPENROUTER_APP_NAME", "AI Router")
    return ProviderConfig(
        name=spec.name,
        label=spec.label,
        kind=spec.kind,
        base_url=_get(env, f"{up}_BASE_URL", spec.base_url).rstrip("/"),
        model=_get(env, f"{up}_MODEL", spec.model),
        api_key=key.strip(),
        needs_key=spec.needs_key,
        needs_enable=spec.needs_enable,
        enabled=_get_bool(env, f"{up}_ENABLED", not spec.needs_enable),
        daily_requests=_get_int(env, f"{up}_DAILY_REQUESTS", 0),
        daily_tokens=_get_int(env, f"{up}_DAILY_TOKENS", 0),
        max_tokens=_get_int(env, f"{up}_MAX_TOKENS", 0),
        extra_headers=headers,
        notes=spec.notes,
    )


@dataclass
class Settings:
    host: str = "0.0.0.0"
    port: int = 8080
    db_path: str = "data/router.db"
    tz: str = "Africa/Cairo"
    order: list[str] = field(default_factory=list)
    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    history_limit: int = 40
    max_tokens: int = 1024
    temperature: float = 0.7
    request_timeout: float = 60.0
    max_retries: int = 2
    retry_base_delay: float = 0.8
    retry_max_delay: float = 8.0
    breaker_threshold: int = 4
    breaker_cooldown: float = 120.0
    breaker_auth_cooldown: float = 3600.0
    rate_limit_cooldown: float = 60.0
    health_probe: bool = False
    health_probe_interval: float = 300.0
    allow_anonymous: bool = True
    rate_limit_per_hour: int = 120
    api_token: str = ""
    telegram_token: str = ""
    telegram_secret: str = ""
    telegram_chats: list[int] = field(default_factory=list)
    turso_url: str = ""
    turso_token: str = ""
    providers: Dict[str, ProviderConfig] = field(default_factory=dict)
    zone: tzinfo = None  # type: ignore

    def provider(self, name: str) -> Optional[ProviderConfig]:
        return self.providers.get(name)


def load_settings(env: Optional[Mapping[str, str]] = None, dotenv: str | Path = ".env") -> Settings:
    if env is None:
        load_dotenv(dotenv)
        env = os.environ

    tz_name = _get(env, "TZ_NAME", "Africa/Cairo")
    zone: tzinfo
    try:
        zone = ZoneInfo(tz_name) if ZoneInfo else None  # type: ignore[assignment]
    except Exception:
        zone = None  # type: ignore[assignment]
    if zone is None:  # pragma: no cover
        from datetime import timezone as _tz
        zone = _tz.utc

    order_raw = _get(env, "AI_ROUTER_ORDER", DEFAULT_ORDER)
    order = [p.strip().lower() for p in order_raw.split(",") if p.strip()]

    providers: Dict[str, ProviderConfig] = {}
    for name, spec in SPECS.items():
        cfg = _provider_from_env(env, spec)
        if name == "demo":
            # الوضع التجريبي متاح دائمًا لكنه لا يعمل إلا لو اتحط في الترتيب
            cfg.base_url = ""
        providers[name] = cfg

    unknown = [p for p in order if p not in providers]
    order = [p for p in order if p in providers]

    s = Settings(
        host=_get(env, "HOST", "0.0.0.0"),
        port=_get_int(env, "PORT", 8080),
        db_path=_get(env, "DB_PATH", "data/router.db"),
        tz=tz_name,
        order=order,
        system_prompt=_get(env, "SYSTEM_PROMPT", DEFAULT_SYSTEM_PROMPT),
        history_limit=_get_int(env, "HISTORY_LIMIT", 40),
        max_tokens=_get_int(env, "MAX_TOKENS", 1024),
        temperature=_get_float(env, "TEMPERATURE", 0.7),
        request_timeout=_get_float(env, "REQUEST_TIMEOUT", 60.0),
        max_retries=_get_int(env, "MAX_RETRIES", 2),
        retry_base_delay=_get_float(env, "RETRY_BASE_DELAY", 0.8),
        retry_max_delay=_get_float(env, "RETRY_MAX_DELAY", 8.0),
        breaker_threshold=_get_int(env, "BREAKER_THRESHOLD", 4),
        breaker_cooldown=_get_float(env, "BREAKER_COOLDOWN", 120.0),
        breaker_auth_cooldown=_get_float(env, "BREAKER_AUTH_COOLDOWN", 3600.0),
        rate_limit_cooldown=_get_float(env, "RATE_LIMIT_COOLDOWN", 60.0),
        health_probe=_get_bool(env, "HEALTH_PROBE", False),
        health_probe_interval=_get_float(env, "HEALTH_PROBE_INTERVAL", 300.0),
        rate_limit_per_hour=_get_int(env, "RATE_LIMIT_PER_HOUR", 120),
        api_token=env.get("API_TOKEN", "").strip(),
        telegram_token=env.get("TELEGRAM_BOT_TOKEN", "").strip(),
        telegram_secret=env.get("TELEGRAM_WEBHOOK_SECRET", "").strip(),
        telegram_chats=_get_int_list(env, "TELEGRAM_ALLOWED_CHAT_ID"),
        turso_url=env.get("TURSO_DATABASE_URL", "").strip(),
        turso_token=env.get("TURSO_AUTH_TOKEN", "").strip(),
        providers=providers,
        zone=zone,
    )
    if unknown:  # pragma: no cover - تنبيه فقط
        s.order = order
    return s


def now_in(settings: Settings) -> datetime:
    return datetime.now(tz=settings.zone)
