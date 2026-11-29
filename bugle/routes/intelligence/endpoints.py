"""Read-only diagnosis summary and history endpoints."""
from flask import Blueprint, g, jsonify, request

from bugle.services import connected_org
from repositories import observability

bp = Blueprint("intelligence", __name__)


def _summary_app():
    name = request.args.get("app", "").strip()
    if not name:
        return None, (jsonify({"error": "app is required"}), 400)
    return name, None


@bp.get("/api/summary")
def summary():
    app_name, error = _summary_app()
    if error:
        return error
    row = observability.latest_summary(g.workspace_id, app_name, org=connected_org())
    if row:
        return jsonify(observability.summary_dict(row))
    return jsonify({
        "app": app_name,
        "health": "unknown",
        "title": "No diagnosis yet",
        "whatHappened": "No summary is available yet.",
        "fix": "Waiting for logs.",
        "createdAt": None,
    })


@bp.get("/api/summary/history")
def summary_history():
    app_name, error = _summary_app()
    if error:
        return error
    return jsonify({
        "app": app_name,
        "history": observability.summary_history(
            g.workspace_id, app_name, org=connected_org()
        ),
    })
