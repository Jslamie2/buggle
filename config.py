"""Configuration for the Bugle multi-user service."""

import os

from dotenv import load_dotenv

load_dotenv()


def _get(name, default=""):
    return os.environ.get(name, default).strip()


PORT = int(_get("PORT", "8080"))
DATABASE_PATH = _get("BUGLE_DATABASE", "./data/bugle.sqlite3")
NEON_DATABASE_URL = _get("NEON_DATABASE_URL")
UPSTASH_REDIS_REST_URL = _get("UPSTASH_REDIS_REST_URL").rstrip("/")
UPSTASH_REDIS_REST_TOKEN = _get("UPSTASH_REDIS_REST_TOKEN")
BUGLE_INGESTION_KEY = _get("BUGLE_INGESTION_KEY")
BUGLE_AGENT_KEY = _get("BUGLE_AGENT_KEY")
CLAUDE_BIN = _get("CLAUDE_BIN", "claude")
BUGGLE_CLAUDE_TARGET = _get("BUGGLE_CLAUDE_TARGET", "local").lower()
BUGGLE_SPRITE_NAME = _get("BUGGLE_SPRITE_NAME", "bugle")
BUGGLE_DIAGNOSER_URL = _get(
    "BUGGLE_DIAGNOSER_URL",
    "https://bugle-ban56.sprites.app/agents/buggle_diagnoser/diagnose",
)
BUGGLE_BLOGGER_URL = _get(
    "BUGGLE_BLOGGER_URL",
    "https://bugle-ban56.sprites.app/agent_blogger/draft",
)
MACHINES_CONNECTOR_ID = _get("BUGLE_MACHINES_CONNECTOR_ID", "bORX26Ihhx0MpA6T7QIuhA")
LOGS_CONNECTOR_ID = _get("BUGLE_LOGS_CONNECTOR_ID", "iSXImytBY230gnLnu8TT9A")
GITHUB_CONNECTOR_ID = _get("BUGLE_GITHUB_CONNECTOR_ID", "_agkxKYI6ykn2PfIf6n9Qg")
NEON_CONNECTOR_ID = _get("BUGLE_NEON_CONNECTOR_ID", "OJMn69QRWta-yO-Ox5DZ6A")
GATEWAY_BASE_URL = _get("BUGLE_GATEWAY_BASE_URL").rstrip("/")
DEFAULT_ORG = _get("BUGLE_ORG", "joe-slamie")
APPS_TTL = int(_get("BUGLE_APPS_TTL", "30"))
SESSION_SECRET = _get("BUGLE_SESSION_SECRET")
ENCRYPTION_KEY = _get("BUGLE_ENCRYPTION_KEY")
COOKIE_SECURE = _get("BUGLE_COOKIE_SECURE", "false").lower() in ("1", "true", "yes")
PROM_METRIC = _get("BUGLE_PROM_METRIC", "fly_app_http_responses_count")
BUGGLE_KEY = _get("BUGGLE_KEY")
MODEL_GATEWAY_URL = _get("BUGLE_MODEL_GATEWAY_URL")
TELEGRAM_API = "https://api.telegram.org"
BUGLE_CORS_ORIGINS = [o.strip() for o in _get("BUGLE_CORS_ORIGINS").split(",") if o.strip()]
# "*" in BUGLE_CORS_ORIGINS allows any origin. Cross-site cookies need
# BUGLE_COOKIE_SAMESITE=None (which browsers only honour with BUGLE_COOKIE_SECURE=true).
COOKIE_SAMESITE = _get("BUGLE_COOKIE_SAMESITE", "Lax").capitalize()
FRONTEND_URL = _get("BUGLE_FRONTEND_URL").rstrip("/")
EMAIL_VERIFICATION = _get("BUGLE_EMAIL_VERIFICATION", "false").lower() in ("1", "true", "yes")
SMTP_HOST = _get("BUGLE_SMTP_HOST")
SMTP_PORT = int(_get("BUGLE_SMTP_PORT", "587"))
SMTP_USERNAME = _get("BUGLE_SMTP_USERNAME")
SMTP_PASSWORD = _get("BUGLE_SMTP_PASSWORD")
MAIL_FROM = _get("BUGLE_MAIL_FROM")
SMTP_STARTTLS = _get("BUGLE_SMTP_STARTTLS", "true").lower() in ("1", "true", "yes")

if not SESSION_SECRET:
    raise RuntimeError("BUGLE_SESSION_SECRET is required. Generate a long random secret.")
if len(SESSION_SECRET) < 32:
    raise RuntimeError("BUGLE_SESSION_SECRET must be at least 32 characters.")
if not ENCRYPTION_KEY:
    raise RuntimeError("BUGLE_ENCRYPTION_KEY is required. Generate one with Fernet.generate_key().")
if EMAIL_VERIFICATION and not (FRONTEND_URL and SMTP_HOST and MAIL_FROM):
    raise RuntimeError("Email verification requires BUGLE_FRONTEND_URL, BUGLE_SMTP_HOST, and BUGLE_MAIL_FROM.")
if BUGGLE_CLAUDE_TARGET not in {"local", "sprite"}:
    raise RuntimeError("BUGGLE_CLAUDE_TARGET must be 'local' or 'sprite'.")
