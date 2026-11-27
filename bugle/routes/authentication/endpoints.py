"""Account and browser-page routes."""
import hashlib
import re
import secrets
import time
from urllib.parse import urlencode
from flask import (
    Blueprint,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
)
from werkzeug.security import check_password_hash, generate_password_hash
from config import (
    DEFAULT_APPS,
    DEFAULT_ORG,
    EMAIL_VERIFICATION,
    FRONTEND_URL,
    MAIL_FROM,
    SMTP_HOST,
)
from bugle.services import (
    _app_cache,
    _cache_lock,
    connected_org,
    create_session_for,
    send_auth_link,
)


from repositories import authentication as auth_repo, workspaces as workspace_repo

bp = Blueprint("auth", __name__)


@bp.get("/")
def index():
    return render_template("index.html")


@bp.get("/status")
def status_page():
    return jsonify({"ok": True, "service": "Buggle API"})


@bp.get("/setup")
def setup():
    if FRONTEND_URL:
        return redirect(FRONTEND_URL)
    return jsonify({"error": "frontend is hosted separately; set BUGLE_FRONTEND_URL"}), 503


def _redirect_frontend_action(path):
    if not FRONTEND_URL:
        return jsonify({"error": "frontend is hosted separately; set BUGLE_FRONTEND_URL"}), 503
    token = request.args.get("token", "")
    target = f"{FRONTEND_URL}/{path}"
    if token:
        target = f"{target}?{urlencode({'token': token})}"
    return redirect(target)


@bp.get("/api/health")
def health():
    org = connected_org(g.workspace_id) if g.user and g.workspace_id else DEFAULT_ORG
    requested = request.args.get("org", "").strip()
    if requested and requested != org:
        return jsonify({"error": "unknown org"}), 400
    apps = DEFAULT_APPS if org == DEFAULT_ORG else []
    if g.user and g.workspace_id:
        with _cache_lock:
            cached = _app_cache.get((g.workspace_id, org))
            if cached and cached["org"] == org:
                apps = cached["apps"]
    return jsonify({"ok": True, "mode": "direct", "org": org, "apps": apps})


@bp.get("/api/auth/session")
def auth_session():
    if not g.user:
        return jsonify({"error": "authentication required"}), 401
    csrf = session.setdefault("csrf_token", secrets.token_urlsafe(32))
    user = g.user
    return jsonify(
        {
            "email": user["email"],
            "authenticated": True,
            "user": {"email": user["email"]},
            "csrf_token": csrf,
            "email_verified": bool(user["email_verified"]),
            "workspaces": workspace_repo.list_workspaces(user["id"]),
            "active_workspace_id": g.workspace_id,
            "fly_connected": bool(g.workspace_id and connected_org(g.workspace_id)),
        }
    )


@bp.post("/api/auth/signup")
def auth_signup():
    ip = hashlib.sha256((request.remote_addr or "unknown").encode()).hexdigest()
    if not auth_repo.allow_auth_attempt(ip, "signup", 5, 3600):
        return jsonify({"error": "too many signup attempts; try again later"}), 429
    body = request.get_json(silent=True) or {}
    email = str(body.get("email", "")).strip().lower()
    password = str(body.get("password", ""))
    if len(email) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        return jsonify({"error": "enter a valid email address"}), 400
    if len(password) < 8 or len(password) > 1024:
        return jsonify({"error": "password must be 8 to 1024 characters"}), 400
    try:
        user = auth_repo.create_user(
            email, generate_password_hash(password, method="scrypt")
        )
    except Exception as exc:
        if "UNIQUE constraint failed" in str(exc):
            return (
                jsonify(
                    {
                        "error": "An account with that email already exists. Log in instead."
                    }
                ),
                409,
            )
        raise
    if EMAIL_VERIFICATION:
        try:
            send_auth_link(user, "verify")
        except Exception:
            return (
                jsonify(
                    {
                        "error": "account created, but verification email could not be sent"
                    }
                ),
                503,
            )
        return (
            jsonify(
                {
                    "ok": True,
                    "verification_required": True,
                    "message": "Check your email for a verification link.",
                }
            ),
            201,
        )
    auth_repo.mark_email_verified(user["id"])
    user, csrf = create_session_for(user["id"])
    return (
        jsonify(
            {"ok": True, "email": email, "user": {"email": email}, "csrf_token": csrf}
        ),
        201,
    )


@bp.post("/api/auth/login")
def auth_login():
    ip = hashlib.sha256((request.remote_addr or "unknown").encode()).hexdigest()
    if not auth_repo.allow_auth_attempt(ip, "login", 10, 900):
        return jsonify({"error": "too many login attempts; try again later"}), 429
    body = request.get_json(silent=True) or {}
    email = str(body.get("email", "")).strip().lower()
    password = str(body.get("password", ""))
    if auth_repo.login_locked(email):
        return (
            jsonify(
                {"error": "Too many failed logins. Wait 15 minutes and try again."}
            ),
            429,
        )
    user = auth_repo.get_user_by_email(email)
    if not user:
        auth_repo.record_login_failure(email)
        if auth_repo.login_locked(email):
            return (
                jsonify(
                    {"error": "Too many failed logins. Wait 15 minutes and try again."}
                ),
                429,
            )
        return jsonify({"error": "No account with that email. Sign up first."}), 404
    if len(password) > 1024 or not check_password_hash(user["password_hash"], password):
        auth_repo.record_login_failure(email)
        if auth_repo.login_locked(email):
            return (
                jsonify(
                    {"error": "Too many failed logins. Wait 15 minutes and try again."}
                ),
                429,
            )
        return jsonify({"error": "Wrong password. Try again."}), 401
    if not user["email_verified"]:
        return (
            jsonify(
                {
                    "error": "verify your email before signing in; request another verification link"
                }
            ),
            403,
        )
    auth_repo.clear_login_failures(email)
    user, csrf = create_session_for(user["id"])
    return jsonify(
        {"ok": True, "email": email, "user": {"email": email}, "csrf_token": csrf}
    )


@bp.post("/api/auth/magic-link/request")
def auth_magic_link_request():
    email = str((request.get_json(silent=True) or {}).get("email", "")).strip().lower()
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        return jsonify({"error": "enter a valid email address"}), 400
    ip = hashlib.sha256((request.remote_addr or "unknown").encode()).hexdigest()
    if not auth_repo.allow_auth_attempt(ip, "magic-link", 5, 900):
        return jsonify({"error": "too many requests; try again later"}), 429
    user = auth_repo.get_user_by_email(email)
    if not user:
        return jsonify({"error": "No account with that email. Sign up first."}), 404
    if not user["email_verified"]:
        return jsonify({"error": "verify your email before using a magic link"}), 403
    if not (FRONTEND_URL and SMTP_HOST and MAIL_FROM):
        return jsonify({"error": "magic link email is not configured"}), 503
    try:
        send_auth_link(user, "magic")
    except Exception:
        return jsonify({"error": "magic link email could not be sent"}), 503
    return jsonify({"ok": True})


@bp.get("/magic-link")
def magic_link_page():
    return _redirect_frontend_action("magic-link")


@bp.post("/api/auth/magic-link/verify")
def auth_magic_link_verify():
    token = str((request.get_json(silent=True) or {}).get("token", ""))
    uid = auth_repo.consume_auth_token(token, "magic") if token else None
    if not uid:
        return jsonify({"error": "magic link is invalid or expired"}), 401
    user, csrf = create_session_for(uid)
    return jsonify({"ok": True, "email": user["email"], "csrf_token": csrf})


@bp.post("/api/auth/resend-verification")
def auth_resend():
    body = request.get_json(silent=True) or {}
    email = str(body.get("email", "")).strip().lower()
    ip = hashlib.sha256((request.remote_addr or "unknown").encode()).hexdigest()
    if not auth_repo.allow_auth_attempt(ip, "resend", 5, 3600):
        return jsonify({"error": "too many requests; try again later"}), 429
    user = auth_repo.get_user_by_email(email)
    if EMAIL_VERIFICATION and user and not user["email_verified"]:
        try:
            send_auth_link(user, "verify")
        except Exception:
            return jsonify({"error": "verification email could not be sent"}), 503
    return jsonify(
        {
            "ok": True,
            "message": "If the account needs verification, a link has been sent.",
        }
    )


@bp.get("/verify")
def verify_page():
    return _redirect_frontend_action("verify")


@bp.post("/api/auth/verify")
def auth_verify():
    token = str((request.get_json(silent=True) or {}).get("token", ""))
    uid = auth_repo.verify_email_token(token) if token else None
    if not uid:
        return jsonify({"error": "verification link is invalid or expired"}), 400
    user, csrf = create_session_for(uid)
    return jsonify({"ok": True, "user": {"email": user["email"]}, "csrf_token": csrf})


@bp.post("/api/auth/forgot-password")
def auth_forgot():
    email = str((request.get_json(silent=True) or {}).get("email", "")).strip().lower()
    ip = hashlib.sha256((request.remote_addr or "unknown").encode()).hexdigest()
    if not auth_repo.allow_auth_attempt(ip, "forgot", 5, 3600):
        return jsonify({"error": "too many requests; try again later"}), 429
    user = auth_repo.get_user_by_email(email)
    if user and user["email_verified"]:
        try:
            send_auth_link(user, "reset")
        except Exception:
            return jsonify({"error": "password reset email could not be sent"}), 503
    return jsonify(
        {
            "ok": True,
            "message": "If a verified account exists, a reset link has been sent.",
        }
    )


@bp.get("/reset-password")
def reset_password_page():
    return _redirect_frontend_action("reset-password")


@bp.post("/api/auth/reset-password")
def auth_reset():
    body = request.get_json(silent=True) or {}
    token = str(body.get("token", ""))
    password = str(body.get("password", ""))
    if len(password) < 8 or len(password) > 1024:
        return jsonify({"error": "password must be 8 to 1024 characters"}), 400
    uid = auth_repo.reset_password_token(
        token, generate_password_hash(password, method="scrypt")
    )
    if not uid:
        return jsonify({"error": "password reset link is invalid or expired"}), 400
    user, csrf = create_session_for(uid)
    return jsonify({"ok": True, "user": {"email": user["email"]}, "csrf_token": csrf})


@bp.post("/api/auth/logout")
def auth_logout():
    if g.user:
        auth_repo.revoke_login_session(
            g.user["id"], session.get("server_session_id")
        )
    session.clear()
    return jsonify({"ok": True})
