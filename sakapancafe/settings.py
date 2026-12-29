"""
Django settings for sakapancafe project.
"""

import os
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv(dotenv_path: Path) -> None:
    """Load simple KEY=VALUE pairs from a .env file if present."""
    if not dotenv_path.is_file():
        return
    for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def _env_bool(name: str, default: bool = False) -> bool:
    val = os.environ.get(name)
    if val is None:
        return default
    return val.strip().lower() in {"1", "true", "yes", "on"}


def _env_list(name: str, default: list[str] | None = None) -> list[str]:
    val = os.environ.get(name)
    if not val:
        return list(default or [])
    return [item.strip() for item in val.split(",") if item.strip()]


def _parse_database_url(url: str) -> dict:
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme in {"postgres", "postgresql", "psql"}:
        return {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": unquote(parsed.path.lstrip("/")),
            "USER": unquote(parsed.username or ""),
            "PASSWORD": unquote(parsed.password or ""),
            "HOST": parsed.hostname or "localhost",
            "PORT": str(parsed.port or 5432),
            "CONN_MAX_AGE": 60,
        }
    if scheme == "sqlite":
        db_name = unquote(parsed.path)
        if not db_name or db_name == "/:memory:":
            return {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}
        return {"ENGINE": "django.db.backends.sqlite3", "NAME": db_name.lstrip("/") if os.name == "nt" and db_name.startswith("/") else db_name}
    raise ValueError(f"Unsupported DATABASE_URL scheme: {scheme}")


_load_dotenv(BASE_DIR / ".env")
# メール送信（Resend）の設定は secrets/mail.env に置く（.env より後なので .env が優先）
_load_dotenv(BASE_DIR / "secrets" / "mail.env")
# お客様用 LINE 公式アカウント（Messaging API）の鍵は secrets/customer_line.env に置く
_load_dotenv(BASE_DIR / "secrets" / "customer_line.env")

HAS_DATABASE_URL = bool(os.environ.get("DATABASE_URL"))
DEBUG = _env_bool("DEBUG", not HAS_DATABASE_URL)
TESTING = len(sys.argv) > 1 and sys.argv[1] == "test"

SECRET_KEY = os.environ.get("SECRET_KEY") or (
    "django-insecure-local-dev-only-sakapancafe" if DEBUG else ""
)
if not SECRET_KEY:
    raise RuntimeError("SECRET_KEY environment variable must be set when DEBUG is False.")

ALLOWED_HOSTS = _env_list(
    "ALLOWED_HOSTS",
    ["127.0.0.1", "localhost", "sakapancafe.com", "www.sakapancafe.com"] if DEBUG else ["sakapancafe.com"],
)

_default_csrf_origins = []
for host in ALLOWED_HOSTS:
    clean = host.lstrip(".")
    if clean and clean != "*":
        _default_csrf_origins.append(f"https://{clean}")
        if DEBUG or clean in {"127.0.0.1", "localhost"}:
            _default_csrf_origins.append(f"http://{clean}")
            _default_csrf_origins.append(f"http://{clean}:8000")

CSRF_TRUSTED_ORIGINS = _env_list("CSRF_TRUSTED_ORIGINS", _default_csrf_origins)

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.sitemaps",
    "accounts.apps.AccountsConfig",
    "sakapansite.apps.SakapansiteConfig",
    "calendarapp.apps.CalendarappConfig",
    "lineops.apps.LineopsConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "sakapancafe.middleware.SecurityHeadersMiddleware",
]

ROOT_URLCONF = "sakapancafe.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "sakapancafe.wsgi.application"

if HAS_DATABASE_URL:
    DATABASES = {
        "default": _parse_database_url(os.environ["DATABASE_URL"]),
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }

# 管理者用 Discord 通知（Discord のチャンネル設定 → 連携サービス → ウェブフック で発行した URL）
DISCORD_WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()

# Google の営業時間（休業日）同期: Places API (New) の API キーと、お店の Place ID
GOOGLE_PLACES_API_KEY = os.environ.get("GOOGLE_PLACES_API_KEY", "").strip()
GOOGLE_PLACE_ID = os.environ.get("GOOGLE_PLACE_ID", "").strip()

# 予約を店舗の Google カレンダーに登録（サービスアカウント方式）
GOOGLE_CALENDAR_ID = os.environ.get("GOOGLE_CALENDAR_ID", "").strip()
GOOGLE_SERVICE_ACCOUNT_FILE = os.environ.get("GOOGLE_SERVICE_ACCOUNT_FILE", "").strip()
if GOOGLE_SERVICE_ACCOUNT_FILE and not os.path.isabs(GOOGLE_SERVICE_ACCOUNT_FILE):
    GOOGLE_SERVICE_ACCOUNT_FILE = str(BASE_DIR / GOOGLE_SERVICE_ACCOUNT_FILE)

# お休み・営業時間の変更・お知らせを読み取る Google カレンダー「さかぱん営業日」の ID
STORE_SCHEDULE_CALENDAR_ID = os.environ.get("STORE_SCHEDULE_CALENDAR_ID", "").strip()

# 管理専用LINE（さかぱん cafe管理専用）の Messaging API
LINE_CHANNEL_SECRET = os.environ.get("LINE_CHANNEL_SECRET", "").strip()
LINE_CHANNEL_ACCESS_TOKEN = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", "").strip()
# 店主用カレンダー画面（LIFF）。LINE Login チャネルのチャネルIDと LIFF ID（どちらも秘密情報ではない）
LINE_LOGIN_CHANNEL_ID = os.environ.get("LINE_LOGIN_CHANNEL_ID", "").strip()
LINE_LIFF_ID = os.environ.get("LINE_LIFF_ID", "").strip()
# お客様用 LINE 公式アカウント（お知らせの一斉送信・メニュー・定型の返事）
CUSTOMER_LINE_CHANNEL_SECRET = os.environ.get("CUSTOMER_LINE_CHANNEL_SECRET", "").strip()
CUSTOMER_LINE_CHANNEL_ACCESS_TOKEN = os.environ.get("CUSTOMER_LINE_CHANNEL_ACCESS_TOKEN", "").strip()

# Google マップ（ビジネスプロフィール）の特別営業時間を自動で合わせる
# GBP_LOCATION: "locations/数字"、GBP_TOKEN_FILE: scripts/gbp_authorize.py で作ったリフレッシュトークン
GBP_LOCATION = os.environ.get("GBP_LOCATION", "").strip()
GBP_TOKEN_FILE = os.environ.get("GBP_TOKEN_FILE", "secrets/gbp_token.json").strip()
if GBP_TOKEN_FILE and not os.path.isabs(GBP_TOKEN_FILE):
    GBP_TOKEN_FILE = str(BASE_DIR / GBP_TOKEN_FILE)

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "sakapancafe-ratelimit",
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "ja"
TIME_ZONE = "Asia/Tokyo"
USE_I18N = True
USE_TZ = True

STATIC_ROOT = BASE_DIR / "static"
STATIC_URL = "/static/"

MEDIA_ROOT = BASE_DIR / "media"
MEDIA_URL = "/media/"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
AUTH_USER_MODEL = "accounts.CustomUser"

AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
]

LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "/"

# Proxy / HTTPS settings (behind steveltn/https-portal)
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
if not DEBUG:
    SESSION_COOKIE_SECURE = _env_bool("SESSION_COOKIE_SECURE", True)
    CSRF_COOKIE_SECURE = _env_bool("CSRF_COOKIE_SECURE", True)
    # ブラウザに「このサイトは必ず HTTPS で開く」と覚えさせる（1年）
    SECURE_HSTS_SECONDS = int(os.environ.get("SECURE_HSTS_SECONDS", "31536000"))

# CSRF トークンはフォームの隠し項目から読むので、JavaScript からクッキーを読めなくしてよい
CSRF_COOKIE_HTTPONLY = True
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
# 管理画面のログインは 8 時間で切れるようにする（共用 PC での放置対策）
SESSION_COOKIE_AGE = 60 * 60 * 8
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"
X_FRAME_OPTIONS = "DENY"

# 管理画面の URL。推測されにくい文字列にしておくと、総当たりのログイン攻撃を受けにくくなる
ADMIN_URL = os.environ.get("ADMIN_URL", "admin/").strip("/") + "/"
LOGIN_URL = f"/{ADMIN_URL}login/"

# API へ送れるデータ量の上限（予約・お問い合わせは数 KB で足りる）
DATA_UPLOAD_MAX_NUMBER_FIELDS = 200

# Email settings (optional; falls back to console/demo when unconfigured)
EMAIL_HOST = os.environ.get("EMAIL_HOST", "")
EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "587"))
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = _env_bool("EMAIL_USE_TLS", True)
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", "さかぱん cafe <info@sakapancafe.com>")
EMAIL_TIMEOUT = 15

# お客様の連絡先を暗号化する鍵（Fernet）。SECRET_KEY とは別にし、本番では必須
CONTACT_ENCRYPTION_KEY = os.environ.get("CONTACT_ENCRYPTION_KEY", "").strip()
EMAIL_BACKEND = (
    "django.core.mail.backends.smtp.EmailBackend"
    if EMAIL_HOST
    else "django.core.mail.backends.locmem.EmailBackend"
)

# Optional Cloudflare Turnstile CAPTCHA
TURNSTILE_SITE_KEY = os.environ.get("TURNSTILE_SITE_KEY", "")
TURNSTILE_SECRET_KEY = os.environ.get("TURNSTILE_SECRET_KEY", "")

# テストの実行中は、本物の外部サービス（Discord・LINE・Google）に絶対に送らない。
# 送り先が必要なテストは、テストの中で override_settings を使って偽の宛先を入れる。
if TESTING:
    DISCORD_WEBHOOK_URL = ""
    LINE_CHANNEL_SECRET = ""
    LINE_CHANNEL_ACCESS_TOKEN = ""
    CUSTOMER_LINE_CHANNEL_SECRET = ""
    CUSTOMER_LINE_CHANNEL_ACCESS_TOKEN = ""
    GOOGLE_CALENDAR_ID = ""
    GOOGLE_SERVICE_ACCOUNT_FILE = ""
    STORE_SCHEDULE_CALENDAR_ID = ""
    GBP_LOCATION = ""
    EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
