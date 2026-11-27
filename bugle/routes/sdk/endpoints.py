"""Fly-identity SDK ingestion and dashboard hit aggregation endpoints."""
import secrets
import time

from flask import Blueprint, g, jsonify, request

from bugle.events import EventEnvelope
from bugle.integrations.redis_rest import RedisUnavailable, redis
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
            g.workspace_id, time.time() - 86400, apps=names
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
    """Return (app_name, machine, workspace_ids, error_response) for a hit.

    Fly identity tokens are the primary credential: the app, machine and org come
    from the signed token, never from the request body. The shared
    BUGLE_INGESTION_KEY remains only as an optional fallback for non-Fly testing.
    """
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        try:
            identity = verify_fly_token(auth[7:].strip(), org_allowed=_org_is_active_somewhere)
        except IdentityError as exc:
            return None, None, None, (jsonify({"error": str(exc)}), 401)
        # Hits carry no org column, and the synced apps table follows each
        # workspace's active org, so only workspaces currently on this org match.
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
            return None, None, None, (
                jsonify({"error": "app is not in an active Bugle organization"}),
                404,
            )
        machine = identity["machine"] or str(body.get("machine", ""))
        return identity["app"], machine, workspace_ids, None

    supplied = request.headers.get("X-Buggle-Key", "")
    if BUGLE_INGESTION_KEY and secrets.compare_digest(supplied, BUGLE_INGESTION_KEY):
        app_name = str(body.get("app", "")).strip()
        if not app_name:
            return None, None, None, (jsonify({"error": "app is required"}), 400)
        workspace_ids = {row.workspace_id for row in App.query.filter_by(name=app_name).all()}
        if len(workspace_ids) != 1:
            return None, None, None, (
                jsonify({"error": "app is unknown or mapped to multiple workspaces"}),
                404,
            )
        return app_name, str(body.get("machine", "")), workspace_ids, None
    return None, None, None, (jsonify({"error": "Fly identity token required"}), 401)


@bp.post("/api/hit")
def hit():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "body must be JSON"}), 400
    app_name, machine, workspace_ids, error = _resolve_hit_source(body)
    if error:
        return error
    try:
        status = int(body.get("status", 0))
        duration = max(0, int(body.get("duration_ms", 0)))
    except (ValueError, TypeError):
        return jsonify({"error": "status and duration_ms must be integers"}), 400
    if not 0 <= status <= 599:
        return jsonify({"error": "status must be between 0 and 599"}), 400
    event = {
        "app": app_name,
        "machine": machine[:128],
        "method": str(body.get("method", ""))[:16],
        "path": str(body.get("path", ""))[:2048],
        "status": status,
        "duration_ms": duration,
        "at": time.time(),
    }
    envelope = EventEnvelope.from_hit(event)
    event["envelope"] = envelope.to_dict()
    try:
        for workspace_id in workspace_ids:
            telemetry.add_workspace_hit(workspace_id, event)
    except Exception:
        return jsonify({"error": "could not store hit"}), 500
    if redis.available:
        try:
            redis.increment(f"bugle:hits:{app_name}", ttl=70)
        except RedisUnavailable:
            pass
    return jsonify({"ok": True})


@bp.get("/api/hits")
def hits():
    org, error = requested_org(g.workspace_id)
    if error:
        return error
    status, apps, detail = fly_app_names(g.workspace_id, org)
    if status != 200:
        return error_json(detail, status)
    counts, recent = telemetry.get_workspace_hits(
        g.workspace_id, time.time() - 60, apps=apps
    )
    last_minute = {name: counts.get(name, 0) for name in apps}
    return jsonify({"last_minute": last_minute, "hits": recent})
