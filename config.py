"""Configuration for the Fly monitoring and SDK telemetry service."""
import os

from dotenv import load_dotenv

load_dotenv()


def _get(name, default=""):
    return os.environ.get(name, default).strip()


PORT = int(_get("PORT", "8080"))
DATABASE_PATH = _get("BUGLE_DATABASE", "./data/bugle.sqlite3")
NEON_DATABASE_URL = _get("DATABASE_URL") or _get("NEON_DATABASE_URL")
UPSTASH_REDIS_REST_URL = _get("UPSTASH_REDIS_REST_URL").rstrip("/")
UPSTASH_REDIS_REST_TOKEN = _get("UPSTASH_REDIS_REST_TOKEN")
BUGLE_SESSION_SECRET = _get("BUGLE_SESSION_SECRET")
BUGLE_ENCRYPTION_KEY = _get("BUGLE_ENCRYPTION_KEY")
BUGGLE_API_SECRET = _get("BUGGLE_API_SECRET")
TELEGRAM_BOT_TOKEN = _get("TELEGRAM_BOT_TOKEN")
TELEGRAM_BOT_USERNAME = _get("TELEGRAM_BOT_USERNAME").lstrip("@")
TELEGRAM_WEBHOOK_SECRET = _get("TELEGRAM_WEBHOOK_SECRET")
APPS_TTL = int(_get("BUGLE_APPS_TTL", "30"))
LOG_POLL_SECONDS = max(15, int(_get("BUGLE_LOG_POLL_SECONDS", "30")))
COOKIE_SECURE = _get("BUGLE_COOKIE_SECURE", "false").lower() in {"1", "true", "yes"}
COOKIE_SAMESITE = _get("BUGLE_COOKIE_SAMESITE", "Lax").capitalize()
BUGLE_CORS_ORIGINS = [
    origin.strip() for origin in _get("BUGLE_CORS_ORIGINS").split(",") if origin.strip()
]

if not BUGLE_SESSION_SECRET:
    raise RuntimeError("BUGLE_SESSION_SECRET is required for CSRF cookie signing.")
if len(BUGLE_SESSION_SECRET) < 32:
    raise RuntimeError("BUGLE_SESSION_SECRET must be at least 32 characters.")
