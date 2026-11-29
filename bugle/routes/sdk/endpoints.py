"""Fly-identity SDK ingestion and dashboard hit aggregation endpoints."""
import hashlib
import secrets
import time

from flask import Blueprint, current_app, g, jsonify, request

from bugle.events import EventEnvelope
from bugle.services import error_json, fly_app_names, requested_org
from bugle.fly_identity import IdentityError, verify_fly_token
from bugle.integrations.redis_rest import redis
from bugle.schemas import (
    HitIngestionRequestSchema,
    HitIngestionResponseSchema,
    HitSchema,
    HitsDashboardResponseSchema,
    load_json_body,
)
from database import db
from models import App, WorkspaceActiveFlyOrganization, WorkspaceFlyOrganization
from repositories import telemetry

bp = Blueprint("sdk", __name__)


def _org_is_active_somewhere(org):
    return (
        db.session.query(WorkspaceFlyOrganization.workspace_id)
        .filter_by(org=org)
        .first()
        is not None
        or db.session.query(WorkspaceActiveFlyOrganization.workspace_id)
        .filter_by(org=org)
        .first() is not None
    )


def _resolve_hit_source():
    """Return (app_name, machine, org, workspace_ids, error_response).

    Fly identity tokens are the primary credential: the app, machine and org come
    from the signed token, never from the request body. No caller-controlled
    app, machine, or organization identity is trusted.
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
                WorkspaceFlyOrganization,
                WorkspaceFlyOrganization.workspace_id == App.workspace_id,
            )
            .filter(
                App.name == identity["app"],
                App.org == identity["org"],
                WorkspaceFlyOrganization.org == identity["org"],
            )
            .all()
        )
        workspace_ids = {row[0] for row in rows}
        if not workspace_ids:
            return None, None, None, None, (
                jsonify({"error": "app is not mapped to this Bugle organization"}),
                404,
            )
        machine = identity["machine"] or ""
        return identity["app"], machine, identity["org"], workspace_ids, None

    return None, None, None, None, (jsonify({"error": "Fly identity token required"}), 401)


@bp.post("/api/hit")
def hit():
    body, error = load_json_body(HitIngestionRequestSchema())
    if error:
        return error
    app_name, machine, org, workspace_ids, error = _resolve_hit_source()
    if error:
        return error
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

    fingerprint_scope = body.get("fingerprint_scope")
    user_fingerprint = body.get("user_fingerprint")
    if fingerprint_scope is None and user_fingerprint is None:
        # Compatibility for old SDK clients: identify this event only, never a user.
        user_fingerprint = hashlib.sha256(
            f"request:{app_name}:{request_id}".encode("utf-8")
        ).hexdigest()
        fingerprint_scope = "request"

    path = body["path"]
    endpoint = body.get("endpoint")
    if endpoint is None or endpoint == "":
        endpoint = path[:512]
    else:
        endpoint = endpoint.strip()

    traffic_type = body.get("traffic_type") or ""

    event = {
        "app": app_name,
        "org": org,
        "machine": machine[:128],
        "method": body["method"],
        "path": path,
        "endpoint": endpoint,
        "request_id": request_id,
        "user_fingerprint": user_fingerprint,
        "fingerprint_scope": fingerprint_scope,
        "traffic_type": traffic_type,
        "status": body["status"],
        "duration_ms": body["duration_ms"],
        "at": time.time(),
    }
    envelope = EventEnvelope.from_hit(event)
    event["envelope"] = envelope.to_dict()
    stored = False
    try:
        for workspace_id in workspace_ids:
            newly_stored = telemetry.add_workspace_hit(workspace_id, event)
            stored = newly_stored or stored
            if newly_stored:
                try:
                    redis.record_hit(workspace_id, org, event)
                except Exception:
                    current_app.logger.warning(
                        "Hit stored in SQL but Redis hot telemetry update failed app=%s org=%s",
                        app_name,
                        org,
                    )
    except Exception:
        return jsonify({"error": "could not store hit"}), 500
    response = {
        "ok": True,
        "duplicate": not stored,
        "hit": {
            key: event[key]
            for key in (
                "app", "org", "machine", "method", "path", "endpoint",
                "request_id", "user_fingerprint", "fingerprint_scope",
                "traffic_type", "status", "duration_ms", "at",
            )
        },
    }
    return jsonify(HitIngestionResponseSchema().dump(response))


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
    response = {
        "last_minute": last_minute,
        "requests_per_minute": request_rates,
        "machine_requests_per_minute": machine_rates,
        "hits": HitSchema(many=True).dump(recent),
    }
    return jsonify(HitsDashboardResponseSchema().dump(response))
