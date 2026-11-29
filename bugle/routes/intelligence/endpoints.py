"""Read-only diagnosis summary and history endpoints."""
from flask import Blueprint, g, jsonify

from bugle.services import connected_org
from bugle.schemas import (
    SummaryHistoryResponseSchema,
    SummaryQuerySchema,
    SummarySchema,
    load_query,
)
from repositories import observability

bp = Blueprint("intelligence", __name__)


@bp.get("/api/summary")
def summary():
    query, error = load_query(SummaryQuerySchema())
    if error:
        return error
    app_name = query["app"].strip()
    if not app_name:
        return jsonify({"error": "app is required"}), 400
    row = observability.latest_summary(g.workspace_id, app_name, org=connected_org())
    if row:
        return jsonify(SummarySchema().dump(row))
    return jsonify(SummarySchema().dump({
        "app_name": app_name,
        "health": "unknown",
        "title": "No diagnosis yet",
        "what_happened": "No summary is available yet.",
        "fix": "Waiting for logs.",
        "created_at": None,
    }))


@bp.get("/api/summary/history")
def summary_history():
    query, error = load_query(SummaryQuerySchema())
    if error:
        return error
    app_name = query["app"].strip()
    if not app_name:
        return jsonify({"error": "app is required"}), 400
    rows = observability.summary_history(
        g.workspace_id, app_name, org=connected_org()
    )
    return jsonify(SummaryHistoryResponseSchema().dump({
        "app": app_name,
        "history": rows,
    }))
