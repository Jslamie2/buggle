"""Single authenticated dispatcher for Sprite-agent backend actions."""

import hmac
import json
import time
import uuid

from flask import Blueprint, current_app, jsonify, request

from bugle.context_builder import build_context
from bugle.integrations.redis_rest import RedisUnavailable, redis
from bugle.integrations.telegram import TelegramBlocked, TelegramUnavailable, send_message
from bugle.schemas import (
    AgentActionRequestSchema,
    AgentActionResponseSchema,
    AgentContextWorkspaceHitSchema,
    DiagnosisSchema,
    IncidentSchema,
    SummarySchema,
    agent_payload_schema,
    load_data,
    load_json_body,
)
from config import BUGGLE_API_SECRET
from database import db
from models import App, Diagnosis, Incident, TelegramConnection, WorkspaceFlyOrganization
from repositories import observability, telemetry

bp = Blueprint("agents", __name__)


def _authorized():
    if not BUGGLE_API_SECRET:
        return False, (jsonify({"error": "internal agent API is not configured"}), 503)
    scheme, _, supplied = request.headers.get("Authorization", "").partition(" ")
    if (
        scheme.lower() != "bearer"
        or len(supplied) > 512
        or not hmac.compare_digest(supplied, BUGGLE_API_SECRET)
    ):
        return False, (jsonify({"error": "unauthorized"}), 401)
    return True, None


def _scope(workspace_id, payload):
    mappings = WorkspaceFlyOrganization.query.filter_by(workspace_id=workspace_id).all()
    requested_org = payload.get("org")
    if requested_org:
        mapping = next((item for item in mappings if item.org == requested_org), None)
    else:
        mapping = mappings[0] if len(mappings) == 1 else None
    if mapping is None:
        return None, (jsonify({"error": "workspace or organization scope was not found"}), 404)
    return mapping.org, None


def _diagnosis_fields(diagnosis):
    health = diagnosis.get("health", "unknown")
    if not isinstance(health, str):
        health = "unknown"
    health = health[:32].lower()
    summary = diagnosis.get("summary", "")
    if not isinstance(summary, str) or not summary.strip():
        summary = "The diagnoser did not provide a summary."
    title = diagnosis.get("summary_label", "")
    if not isinstance(title, str) or not title.strip():
        issues = diagnosis.get("issues", [])
        first = issues[0] if isinstance(issues, list) and issues else {}
        title = first.get("title", "Issue summary") if isinstance(first, dict) else str(first)
    solution = diagnosis.get("solution", {})
    if not isinstance(solution, dict):
        solution = {}
    steps = solution.get("steps", [])
    if not isinstance(steps, list):
        steps = []
    fix_parts = [str(step).strip() for step in steps[:20] if isinstance(step, str) and step.strip()]
    prevention = solution.get("prevention")
    if isinstance(prevention, str) and prevention.strip():
        fix_parts.append("Prevention: " + prevention.strip())
    fix = "\n".join(fix_parts) or str(solution.get("summary", "No specific fix was identified."))
    return health, str(title)[:160], summary[:4000], fix[:4000]


def _store_diagnosis(workspace_id, org, app_name, diagnosis):
    health, title, summary, fix = _diagnosis_fields(diagnosis)
    saved_summary = observability.save_summary(
        workspace_id,
        app_name,
        f"Health: {health}. {summary}",
        fix,
        org=org,
        health=health,
        title=title,
        diagnosis=diagnosis,
    )

    diagnosis_row = Diagnosis(
        id=str(uuid.uuid4()),
        workspace_id=workspace_id,
        org=org,
        app_name=app_name,
        health=health,
        title=title,
        payload=diagnosis,
        created_at=time.time(),
    )
    db.session.add(diagnosis_row)
    incident = diagnosis.get("incident")
    if isinstance(incident, dict):
        fingerprint = str(incident.get("fingerprint", ""))[:128]
        if fingerprint:
            row = Incident.query.filter_by(
                workspace_id=workspace_id,
                org=org,
                app_name=app_name,
                fingerprint=fingerprint,
            ).first()
            if row is None:
                row = Incident(
                    id=str(uuid.uuid4()),
                    workspace_id=workspace_id,
                    org=org,
                    app_name=app_name,
                    fingerprint=fingerprint,
                    title=title,
                    severity=str(diagnosis.get("severity", "unknown"))[:32],
                    occurrences=1,
                    last_seen_at=time.time(),
                    payload=incident,
                )
                db.session.add(row)
            else:
                row.title = title
                row.severity = str(diagnosis.get("severity", row.severity))[:32]
                try:
                    occurrences = int(incident.get("occurrences", 1) or 1)
                except (TypeError, ValueError):
                    occurrences = 1
                row.occurrences = max(row.occurrences, occurrences)
                row.last_seen_at = time.time()
                row.payload = incident
    db.session.commit()
    saved_summary = SummarySchema().dump(saved_summary)
    _cache_summary(workspace_id, org, app_name, saved_summary)
    return {"summary": saved_summary, "diagnosis_id": diagnosis_row.id}


def _cache_summary(workspace_id, org, app_name, summary):
    try:
        redis.cache_summary(workspace_id, org, app_name, summary)
    except RedisUnavailable:
        pass


def _get_app_context(workspace_id, org, app_name):
    try:
        context = json.loads(build_context(workspace_id, app_name, org=org))
    except (ValueError, RuntimeError):
        return None, (jsonify({"error": "could not assemble app context"}), 503)

    recent_hits = telemetry.get_recent_workspace_hits(
        workspace_id, time.time() - 86400, app_name, org, limit=50
    )
    context["recent_hits"] = AgentContextWorkspaceHitSchema(many=True).dump(recent_hits)
    diagnoses = Diagnosis.query.filter_by(
        workspace_id=workspace_id, org=org, app_name=app_name
    ).order_by(Diagnosis.created_at.desc()).limit(10).all()
    context["diagnoses"] = DiagnosisSchema(many=True).dump(diagnoses)
    for diagnosis in context["diagnoses"]:
        diagnosis["payload"] = _bounded_diagnosis(diagnosis["payload"])
    incidents = Incident.query.filter_by(
        workspace_id=workspace_id, org=org, app_name=app_name
    ).order_by(Incident.last_seen_at.desc()).limit(10).all()
    context["incidents"] = IncidentSchema(many=True).dump(incidents)
    context["summary_history"] = observability.summary_history(
        workspace_id, app_name, org=org, limit=10
    )
    context["summary_history"] = SummarySchema(many=True).dump(context["summary_history"])
    while len(json.dumps(context, ensure_ascii=False, separators=(",", ":"))) > 58_000:
        for key in ("diagnoses", "incidents", "summary_history", "recent_hits", "recent_logs"):
            if context.get(key):
                context[key].pop()
                break
        else:
            break
    return context, None


def _get_context(workspace_id, org, payload):
    app_name = payload.get("app")
    if app_name is not None:
        if not isinstance(app_name, str) or not app_name.strip():
            return None, (jsonify({"error": "payload.app must be a non-empty string"}), 400)
        return _get_app_context(workspace_id, org, app_name.strip()[:255])

    apps = App.query.filter_by(workspace_id=workspace_id, org=org).order_by(App.name).limit(20).all()
    contexts = []
    for app in apps:
        context, error = _get_app_context(workspace_id, org, app.name)
        if error:
            return None, error
        contexts.append(context)
    workspace_context = {"organization": org, "apps": contexts}
    while len(json.dumps(workspace_context, ensure_ascii=False, separators=(",", ":"))) > 58_000:
        shortened = False
        for context in contexts:
            logs = context.get("recent_logs", [])
            if len(logs) > 1:
                context["recent_logs"] = logs[: len(logs) // 2]
                shortened = True
        if not shortened:
            if contexts:
                contexts.pop()
            else:
                break
    return workspace_context, None


def _bounded_diagnosis(payload):
    """Avoid returning oversized raw agent output in future context requests."""
    if not isinstance(payload, dict):
        return {"summary": str(payload)[:1000]}
    selected = {
        key: payload[key]
        for key in ("health", "severity", "confidence", "summary_label", "summary", "issues", "solution", "incident")
        if key in payload
    }
    if len(json.dumps(selected, ensure_ascii=False)) <= 4000:
        return selected
    return {
        "health": str(payload.get("health", "unknown"))[:32],
        "summary_label": str(payload.get("summary_label", "Issue summary"))[:160],
        "summary": str(payload.get("summary", ""))[:2500],
        "truncated": True,
    }


@bp.post("/api/agents")
def dispatch_agent_action():
    allowed, error = _authorized()
    if not allowed:
        return error
    body, error = load_json_body(AgentActionRequestSchema())
    if error:
        return error
    action = body["action"]
    workspace_id = body["workspace_id"]
    payload, error = load_data(
        agent_payload_schema(action), body["payload"]
    )
    if error:
        return error
    workspace_id = workspace_id.strip()
    org, error = _scope(workspace_id, payload)
    if error:
        return error

    if action == "get_context":
        context, error = _get_context(workspace_id, org, payload)
        if error:
            return error
        return jsonify(AgentActionResponseSchema().dump({
            "action": action, "workspace_id": workspace_id, "org": org, "context": context
        }))

    if action in {"store_diagnosis", "store_summary"}:
        app_name = payload.get("app")
        if not isinstance(app_name, str) or not app_name.strip():
            return jsonify({"error": "payload.app is required"}), 400
        app_name = app_name.strip()[:255]
        if action == "store_diagnosis":
            diagnosis = payload["diagnosis"]
            saved = _store_diagnosis(workspace_id, org, app_name, diagnosis)
            current_app.logger.info(
                "Diagnosis stored app=%s org=%s health=%s title=%s",
                app_name,
                org,
                saved["summary"].get("health", "unknown"),
                saved["summary"].get("title", "Issue summary"),
            )
        else:
            saved_row = observability.save_summary(
                workspace_id,
                app_name,
                payload["summary"][:4000],
                payload["fix"][:4000],
                org=org,
                health=payload["health"][:32],
                title=payload["title"][:160],
            )
            saved = SummarySchema().dump(saved_row)
            _cache_summary(workspace_id, org, app_name, saved)
            current_app.logger.info(
                "Summary stored app=%s org=%s health=%s title=%s",
                app_name,
                org,
                saved.get("health", "unknown"),
                saved.get("title", "Health summary"),
            )
        return jsonify(AgentActionResponseSchema().dump({
            "action": action, "workspace_id": workspace_id, "org": org, "result": saved
        }))

    link = TelegramConnection.query.filter_by(workspace_id=workspace_id, org=org).first()
    if action == "get_link_status":
        return jsonify(AgentActionResponseSchema().dump({
            "action": action,
            "workspace_id": workspace_id,
            "connected": bool(link),
        }))

    message = payload["text"]
    if link is None:
        return jsonify({"error": "Telegram is not connected", "connected": False}), 404
    try:
        send_message(link.chat_id, message.strip())
    except TelegramBlocked:
        db.session.delete(link)
        db.session.commit()
        return jsonify({"error": "Telegram bot was blocked; the link was removed", "connected": False}), 410
    except TelegramUnavailable as exc:
        return jsonify({"error": str(exc)}), 502
    current_app.logger.info("Telegram message sent workspace=%s org=%s", workspace_id, org)
    return jsonify(AgentActionResponseSchema().dump({
        "action": action, "workspace_id": workspace_id, "sent": True
    }))
