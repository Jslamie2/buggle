"""Application services shared by the Flask route blueprints."""

import hashlib
import re
import secrets
import smtplib
import time
from concurrent.futures import ThreadPoolExecutor
from email.message import EmailMessage
from urllib.parse import quote, urlencode

import requests
from flask import g, jsonify, request, session

from config import (
    APPS_TTL,
    DEFAULT_APPS,
    DEFAULT_ORG,
    EMAIL_VERIFICATION,
    FRONTEND_URL,
    MAIL_FROM,
    SMTP_HOST,
    SMTP_PASSWORD,
    SMTP_PORT,
    SMTP_STARTTLS,
    SMTP_USERNAME,
)


from repositories import (
    authentication as auth_repo,
    workspaces as workspace_repo,
    fly_connections as fly_repo,
    telemetry as telemetry_repo,
)


MACHINES_API = "https://api.machines.dev"
FLY_API = "https://api.fly.io"
_app_cache = {}
_machine_cache = {}
_cache_lock = __import__("threading").RLock()
# (workspace_id, org) pairs whose saved Fly token Fly rejected as invalid/expired.
# Cleared when a new token is saved. Per-process; the error code below is the
# source of truth for the UI on every response.
_invalid_tokens = set()
_apps_executor = ThreadPoolExecutor(max_workers=8, thread_name_prefix="bugle-fly-read")


def fly_headers(token, scheme="Bearer"):
    # Fly APIs use different auth scheme labels for their API families.
    for prefix in ("Bearer ", "FlyV1 "):
        if token.startswith(prefix):
            token = token[len(prefix) :]
            break
    return {"Authorization": f"{scheme} {token}"}


def send_email(to_address, subject, body):
    if not (SMTP_HOST and MAIL_FROM):
        raise RuntimeError("Email delivery is not configured")
    message = EmailMessage()
    message["From"] = MAIL_FROM
    message["To"] = to_address
    message["Subject"] = subject
    message.set_content(body)
    if not SMTP_STARTTLS and SMTP_PORT == 465:
        with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=15) as smtp:
            if SMTP_USERNAME:
                smtp.login(SMTP_USERNAME, SMTP_PASSWORD)
            smtp.send_message(message)
    else:
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15) as smtp:
            if SMTP_STARTTLS:
                smtp.starttls()
            if SMTP_USERNAME:
                smtp.login(SMTP_USERNAME, SMTP_PASSWORD)
            smtp.send_message(message)


def create_session_for(user_id):
    user = auth_repo.get_user(user_id)
    workspaces = workspace_repo.list_workspaces(user_id)
    session.clear()
    session.permanent = True
    session["user_id"] = user_id
    session["session_version"] = user["session_version"]
    session["workspace_id"] = workspaces[0]["id"] if workspaces else ""
    session["csrf_token"] = secrets.token_urlsafe(32)
    server_session_id = secrets.token_urlsafe(40)
    auth_repo.create_login_session(
        user_id, server_session_id, time.time() + 30 * 86400
    )
    session["server_session_id"] = server_session_id
    return user, session["csrf_token"]


def send_auth_link(user, kind):
    if not FRONTEND_URL:
        raise RuntimeError("BUGLE_FRONTEND_URL is required to create frontend auth links")
    raw_token = secrets.token_urlsafe(40)
    ttl = 24 * 3600 if kind == "verify" else (900 if kind == "magic" else 3600)
    auth_repo.create_auth_token(user["id"], kind, raw_token, time.time() + ttl)
    route = {"verify": "verify", "magic": "magic-link", "reset": "reset-password"}[kind]
    link = f"{FRONTEND_URL}/{route}?{urlencode({'token': raw_token})}"
    if kind == "verify":
        send_email(
            user["email"],
            "Verify your Bugle account",
            f"Use this link to verify your Bugle account (expires in 24 hours):\n\n{link}\n",
        )
    elif kind == "magic":
        send_email(
            user["email"],
            "Your Bugle sign-in link",
            f"Use this one-time link to sign in to Bugle (expires in 15 minutes):\n\n{link}\n",
        )
    else:
        send_email(
            user["email"],
            "Reset your Bugle password",
            f"Use this link to reset your Bugle password (expires in 1 hour):\n\n{link}\n",
        )


def token_invalid(workspace_id, org):
    return (workspace_id, org) in _invalid_tokens


def clear_token_invalid(workspace_id, org=None):
    with _cache_lock:
        for key in [k for k in _invalid_tokens if k[0] == workspace_id and (org is None or k[1] == org)]:
            _invalid_tokens.discard(key)


def _check_token_rejected(workspace_id, connection, status):
    """Fly answers 401 for expired/revoked tokens: flag the org and tell the UI to reconnect."""
    if status != 401:
        return None
    with _cache_lock:
        _invalid_tokens.add((workspace_id, connection["org"]))
    return 409, {
        "error": f"The saved Fly token for organization '{connection['org']}' is invalid or has expired. Paste a new token to reconnect.",
        "code": "fly_token_invalid",
        "org": connection["org"],
    }


def fly_get(workspace_id, base, path, params=None, scheme="Bearer", timeout=10, org=None):
    connection = (
        fly_repo.get_workspace_org_connection(workspace_id, org)
        if org else fly_repo.get_workspace_connection(workspace_id)
    )
    if not connection:
        return 409, {"error": "connect a Fly organization first"}
    try:
        response = requests.get(
            f"{base}{path}",
            params=params,
            headers=fly_headers(connection["token"], scheme),
            timeout=timeout,
        )
        rejected = _check_token_rejected(workspace_id, connection, response.status_code)
        if rejected:
            return rejected
        try:
            return response.status_code, response.json()
        except ValueError:
            return response.status_code, {"raw": response.text}
    except requests.RequestException as exc:
        return 502, {"error": str(exc)}


def fly_post(workspace_id, base, path, scheme="Bearer", org=None):
    connection = (
        fly_repo.get_workspace_org_connection(workspace_id, org)
        if org else fly_repo.get_workspace_connection(workspace_id)
    )
    if not connection:
        return 409, {"error": "connect a Fly organization first"}
    try:
        response = requests.post(
            f"{base}{path}",
            headers=fly_headers(connection["token"], scheme),
            timeout=15,
        )
        rejected = _check_token_rejected(workspace_id, connection, response.status_code)
        if rejected:
            return rejected
        try:
            return response.status_code, response.json()
        except ValueError:
            return response.status_code, {"raw": response.text}
    except requests.RequestException as exc:
        return 502, {"error": str(exc)}


def connected_org(workspace_id):
    connection = fly_repo.get_workspace_connection(workspace_id)
    return connection["org"] if connection else None


def requested_org(workspace_id):
    org = connected_org(workspace_id)
    requested = request.args.get("org", "").strip()
    if requested and requested != org:
        return None, (jsonify({"error": "unknown org"}), 400)
    if not org:
        return None, (jsonify({"error": "connect a Fly organization first"}), 409)
    return org, None


def fly_app_names(workspace_id, org=None, force=False):
    org = org or connected_org(workspace_id)
    if not org:
        return 409, [], {"error": "connect a Fly organization first"}
    now = time.time()
    cache_key = (workspace_id, org)
    with _cache_lock:
        cached = _app_cache.get(cache_key)
        if not force and cached and cached["org"] == org and now - cached["at"] < APPS_TTL:
            return 200, list(cached["apps"]), None
    status, data = fly_get(workspace_id, MACHINES_API, "/v1/apps", {"org_slug": org}, org=org)
    if status != 200:
        return status, [], data
    apps = data.get("apps", []) if isinstance(data, dict) else []
    names = sorted(a["name"] for a in apps if isinstance(a, dict) and a.get("name"))
    if org == DEFAULT_ORG and DEFAULT_APPS:
        available = set(names)
        names = [name for name in DEFAULT_APPS if name in available]
    with _cache_lock:
        _app_cache[cache_key] = {"at": now, "org": org, "apps": names}
    return 200, names, None


def app_belongs_to_user(workspace_id, app_name, org=None):
    status, apps, error = fly_app_names(workspace_id, org)
    if status != 200:
        return status, False, error
    return 200, app_name in apps, None


def get_machines(workspace_id, app_name, org=None, force=False):
    org = org or connected_org(workspace_id)
    now = time.time()
    key = (workspace_id, org, app_name)
    with _cache_lock:
        cached = _machine_cache.get(key)
        if not force and cached and now - cached["at"] < 12:
            return 200, cached["machines"]
    status, data = fly_get(
        workspace_id,
        MACHINES_API,
        f"/v1/apps/{quote(app_name, safe='')}/machines",
        org=org,
    )
    if status == 200 and isinstance(data, list):
        with _cache_lock:
            _machine_cache[key] = {"at": now, "machines": data}
        return 200, data
    return status if status != 200 else 502, data


def error_json(data, status):
    return jsonify(data), status


def _context_counts():
    org, error = requested_org(g.workspace_id)
    if error:
        return None, error
    status, apps, detail = fly_app_names(g.workspace_id, org)
    if status != 200:
        return None, error_json(detail, status)
    counts, recent = telemetry_repo.get_workspace_hits(g.workspace_id, time.time() - 60)
    return {
        "apps": apps,
        "counts": {name: counts.get(name, 0) for name in apps},
        "hits": recent,
    }, None


def _redacted_log_lines(value):
    """Keep summaries grounded in log severity while never echoing raw messages."""
    if not isinstance(value, list):
        return []
    levels = []
    for item in value[:100]:
        if isinstance(item, dict):
            level = str(item.get("level", item.get("severity", ""))).lower()
            if level in {"error", "err", "fatal", "critical", "warning", "warn"}:
                levels.append(level)
    return levels
