"""Fly-identity SDK ingestion and dashboard hit aggregation endpoints."""
import hashlib
import re
import secrets
import time

from flask import Blueprint, g, jsonify, request

from bugle.events import EventEnvelope
from config import BUGLE_INGESTION_KEY
from bugle.services import error_json, fly_app_names, requested_org
from bugle.fly_identity import IdentityError, verify_fly_token
from database import db
from models import App, WorkspaceActiveFlyOrganization
from repositories import observability, telemetry

bp = Blueprint("sdk", __name__)


@bp.get("/api/installations")
def list_installations():
    org, error = requested_org(g.workspace_id)
    if error:
        return error
    status, names, detail = fly_app_names(g.workspace_id, org)
    if status != 200:
        return error_json(detail, status)
    reporting = {
        name for name, count in telemetry.get_workspace_hits(
            g.workspace_id, time.time() - 86400, apps=names, org=org
        )[0].items() if count
    }
    return jsonify(
        {
            "apps": [{"app": name, "configured": True, "reporting": name in reporting} for name in names],
            "keyMode": "fly-identity",
        }
    )


@bp.post("/api/installations")
def create_installation():
    return (
        jsonify(
            {
                "error": "No key is needed. Add the Bugle SDK middleware to a Fly app and it authenticates with its Fly machine identity."
            }
        ),
        410,
    )


@bp.delete("/api/installations/<app_name>")
def revoke_installation(app_name):
    return jsonify({"error": "Keys are not used; the SDK authenticates with Fly machine identity."}), 410


def _org_is_active_somewhere(org):
    return (
        db.session.query(WorkspaceActiveFlyOrganization.workspace_id)
        .filter_by(org=org)
        .first()
        is not None
    )


def _resolve_hit_source(body):
    """Return (app_name, machine, org, workspace_ids, error_response).

    Fly identity tokens are the primary credential: the app, machine and org come
    from the signed token, never from the request body. The shared
    BUGLE_INGESTION_KEY remains only as an optional fallback for non-Fly testing.
    """
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        try:
            identity = verify_fly_token(auth[7:].strip(), org_allowed=_org_is_active_somewhere)
        except IdentityError as exc:
            return None, None, None, None, (jsonify({"error": str(exc)}), 401)
        rows = (
            db.session.query(App.workspace_id)
            .join(
                WorkspaceActiveFlyOrganization,
                WorkspaceActiveFlyOrganization.workspace_id == App.workspace_id,
            )
            .filter(
                App.name == identity["app"],
                WorkspaceActiveFlyOrganization.org == identity["org"],
            )
            .all()
        )
        workspace_ids = {row[0] for row in rows}
        if not workspace_ids:
            return None, None, None, None, (
                jsonify({"error": "app is not in an active Bugle organization"}),
                404,
            )
        machine = identity["machine"] or ""
        return identity["app"], machine, identity["org"], workspace_ids, None

    supplied = request.headers.get("X-Buggle-Key", "")
    if BUGLE_INGESTION_KEY and secrets.compare_digest(supplied, BUGLE_INGESTION_KEY):
        app_name = str(body.get("app", "")).strip()
        if not app_name:
            return None, None, None, None, (jsonify({"error": "app is required"}), 400)
        rows = (
            db.session.query(App.workspace_id, WorkspaceActiveFlyOrganization.org)
            .join(
                WorkspaceActiveFlyOrganization,
                WorkspaceActiveFlyOrganization.workspace_id == App.workspace_id,
            )
            .filter(App.name == app_name)
            .all()
        )
        mappings = {(workspace_id, org) for workspace_id, org in rows}
        if len(mappings) != 1:
            return None, None, None, None, (
                jsonify({"error": "app is unknown or mapped to multiple workspaces or organizations"}),
                404,
            )
        workspace_id, org = next(iter(mappings))
        return app_name, str(body.get("machine", "")), org, {workspace_id}, None
    return None, None, None, None, (jsonify({"error": "Fly identity token required"}), 401)


@bp.post("/api/hit")
def hit():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "body must be JSON"}), 400
    app_name, machine, org, workspace_ids, error = _resolve_hit_source(body)
    if error:
        return error
    try:
        status = int(body.get("status", 0))
        duration = max(0, int(body.get("duration_ms", 0)))
    except (ValueError, TypeError):
        return jsonify({"error": "status and duration_ms must be integers"}), 400
    if not 0 <= status <= 599:
        return jsonify({"error": "status must be between 0 and 599"}), 400
    raw_request_id = body.get("request_id")
    if raw_request_id is None or raw_request_id == "":
        request_id = secrets.token_urlsafe(24)
    elif (
        not isinstance(raw_request_id, str)
        or not raw_request_id.strip()
        or len(raw_request_id) > 64
        or any(ord(char) < 32 for char in raw_request_id)
    ):
        return jsonify({"error": "request_id must be a non-empty string of at most 64 characters"}), 400
    else:
        request_id = raw_request_id.strip()

    raw_scope = body.get("fingerprint_scope")
    raw_fingerprint = body.get("user_fingerprint")
    if raw_scope is None and raw_fingerprint is None:
        # Compatibility for old SDK clients: identify this event only, never a user.
        user_fingerprint = hashlib.sha256(
            f"request:{app_name}:{request_id}".encode("utf-8")
        ).hexdigest()
        fingerprint_scope = "request"
    else:
        if not isinstance(raw_scope, str) or raw_scope not in {"user", "request"}:
            return jsonify({"error": "fingerprint_scope must be 'user' or 'request'"}), 400
        if not isinstance(raw_fingerprint, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", raw_fingerprint):
            return jsonify({"error": "user_fingerprint must be a 64-character hexadecimal value"}), 400
        user_fingerprint = raw_fingerprint.lower()
        fingerprint_scope = raw_scope

    path = body.get("path", "")
    if not isinstance(path, str):
        return jsonify({"error": "path must be a string"}), 400
    path = path[:2048]
    endpoint = body.get("endpoint")
    if endpoint is None or endpoint == "":
        endpoint = path[:512]
    elif not isinstance(endpoint, str):
        return jsonify({"error": "endpoint must be a string"}), 400
    elif len(endpoint) > 512:
        return jsonify({"error": "endpoint must be at most 512 characters"}), 400
    else:
        endpoint = endpoint.strip()

    raw_traffic_type = body.get("traffic_type", "")
    if raw_traffic_type not in (None, "", "browser", "user"):
        return jsonify({"error": "traffic_type must be 'browser', 'user', or empty"}), 400
    traffic_type = raw_traffic_type or ""

    event = {
        "app": app_name,
        "org": org,
        "machine": machine[:128],
        "method": str(body.get("method", ""))[:16],
        "path": path,
        "endpoint": endpoint,
        "request_id": request_id,
        "user_fingerprint": user_fingerprint,
        "fingerprint_scope": fingerprint_scope,
        "traffic_type": traffic_type,
        "status": status,
        "duration_ms": duration,
        "at": time.time(),
    }
    envelope = EventEnvelope.from_hit(event)
    event["envelope"] = envelope.to_dict()
    stored = False
    try:
        for workspace_id in workspace_ids:
            stored = telemetry.add_workspace_hit(workspace_id, event) or stored
    except Exception:
        return jsonify({"error": "could not store hit"}), 500
    return jsonify({
        "ok": True,
        "duplicate": not stored,
        "hit": {
            key: event[key]
            for key in (
                "app", "org", "machine", "method", "path", "endpoint",
                "request_id", "user_fingerprint", "fingerprint_scope",
                "traffic_type",
                "status", "duration_ms", "at",
            )
        },
    })


@bp.get("/api/hits")
def hits():
    org, error = requested_org(g.workspace_id)
    if error:
        return error
    status, apps, detail = fly_app_names(g.workspace_id, org)
    if status != 200:
        return error_json(detail, status)
    since = time.time() - 60
    counts, recent = telemetry.get_workspace_hits(
        g.workspace_id, since, apps=apps, org=org
    )
    last_minute = {name: counts.get(name, 0) for name in apps}
    rates = telemetry.get_workspace_request_rates(
        g.workspace_id, since, apps=apps, org=org
    )
    empty_rate = {
        "user": 0,
        "unique_users": 0,
        "organic": 0,
        "browser": 0,
        "total": 0,
    }
    request_rates = {
        name: rates["apps"].get(name, empty_rate)
        for name in apps
    }
    machine_rates = {name: rates["machines"].get(name, {}) for name in apps}
    return jsonify(
        {
            "last_minute": last_minute,
            "requests_per_minute": request_rates,
            "machine_requests_per_minute": machine_rates,
            "hits": recent,
        }
    )
