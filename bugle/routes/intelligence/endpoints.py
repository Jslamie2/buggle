"""Asynchronous chat jobs and database-backed summary history."""
import hashlib
import json
import time
import uuid

from flask import Blueprint, current_app, g, jsonify, request
import requests

from bugle.context_builder import build_context
from bugle.integrations.redis_rest import RedisUnavailable, redis
from repositories import blogger as blogger_repo
from repositories import observability
from bugle.services import connected_org
from bugle.workers import notify_job_queued
from config import BUGGLE_BLOGGER_URL, BUGGLE_DIAGNOSER_URL

bp = Blueprint("intelligence", __name__)

AGENT_CHAT_MAX_MESSAGE_CHARS = 2000
AGENT_CHAT_MAX_HISTORY_MESSAGES = 6


def _select_app(app_name):
    apps = observability.list_app_snapshots(g.workspace_id, app_name)
    if app_name:
        return (apps[0]["name"], None) if apps else (None, (jsonify({"error": "app not found"}), 404))
    if len(apps) == 1:
        return apps[0]["name"], None
    if not apps:
        return None, (jsonify({"error": "no Fly apps are synced yet"}), 409)
    return None, (jsonify({"error": "app is required when the workspace has multiple apps"}), 400)


def _enqueue(kind, app_name, **fields):
    job_id = str(uuid.uuid4())
    org = connected_org(g.workspace_id)
    job = {"jobId": job_id, "kind": kind, "workspaceId": g.workspace_id, "org": org, "app": app_name, **fields}
    redis.set_job(job_id, {"status": "queued", "workspaceId": g.workspace_id, "org": org, "app": app_name})
    redis.push("bugle:chat:queue", job)
    notify_job_queued()
    return job_id


def _agent_chat_history(value):
    if not isinstance(value, list):
        return []
    turns = []
    for item in value[-AGENT_CHAT_MAX_HISTORY_MESSAGES:]:
        if not isinstance(item, dict) or item.get("role") not in {"user", "assistant"}:
            continue
        content = item.get("content", "")
        if isinstance(content, (dict, list)):
            content = json.dumps(content, ensure_ascii=False)
        if isinstance(content, str) and content.strip():
            turns.append(f"{item['role']}: {content.strip()[:1500]}")
    return turns


def _agent_reply_message(agent, reply):
    """Turn each specialist's JSON response into readable chat text."""
    if agent == "diagnoser":
        health = reply.get("health")
        summary = reply.get("summary") or reply.get("summary_label")
        lines = []
        if isinstance(health, str):
            lines.append(f"Health: {health}.")
        if isinstance(summary, str) and summary.strip():
            lines.append(summary.strip())
        issues = reply.get("issues")
        if isinstance(issues, list) and issues:
            lines.append("Issues:")
            for issue in issues[:5]:
                if isinstance(issue, str):
                    title = issue
                elif isinstance(issue, dict):
                    title = issue.get("title") or issue.get("name") or issue.get("summary")
                    evidence = issue.get("evidence")
                    if isinstance(evidence, str) and evidence:
                        title = f"{title or 'Issue'} — {evidence}"
                else:
                    continue
                if isinstance(title, str) and title.strip():
                    lines.append(f"• {title.strip()[:500]}")
        solution = reply.get("solution")
        if isinstance(solution, dict):
            solution_summary = solution.get("summary") or solution.get("summary_label")
            if isinstance(solution_summary, str) and solution_summary.strip():
                lines.append(f"Suggested fix: {solution_summary.strip()}")
            steps = solution.get("steps")
            if isinstance(steps, list):
                for index, step in enumerate(steps[:5], 1):
                    if isinstance(step, str) and step.strip():
                        lines.append(f"{index}. {step.strip()[:500]}")
            prevention = solution.get("prevention")
            if isinstance(prevention, str) and prevention.strip():
                lines.append(f"Prevention: {prevention.strip()[:500]}")
        if lines:
            return "\n".join(lines)
        raw = reply.get("raw")
        return str(raw)[:2000] if raw else "The Diagnoser returned no readable summary."

    if reply.get("requestError"):
        return f"The Blogger agent reported an error: {reply['requestError']}"
    verdict = reply.get("verdict")
    lines = [verdict.strip()] if isinstance(verdict, str) and verdict.strip() else []
    post = reply.get("post")
    if reply.get("blogworthy") is True and isinstance(post, dict):
        title = post.get("title")
        if isinstance(title, str) and title.strip():
            lines.append(f"Draft created: {title.strip()}")
        state = reply.get("state")
        if isinstance(state, str) and state.strip():
            lines.append(f"Draft status: {state.strip()}.")
    elif reply.get("blogworthy") is False and not lines:
        lines.append("The Blogger agent did not find this incident suitable for a post.")
    if lines:
        return "\n".join(lines)
    raw = reply.get("raw")
    return str(raw)[:2000] if raw else "The Blogger agent returned no readable response."


@bp.get("/api/agents")
def agent_list():
    return jsonify({"agents": ["diagnoser", "blogger"]})


@bp.post("/api/agents/chat")
def agent_chat():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "body must be JSON"}), 400

    agent = str(body.get("agent", "")).strip().lower()
    if agent not in {"diagnoser", "blogger"}:
        return jsonify({"error": "agent must be 'diagnoser' or 'blogger'"}), 400
    message = body.get("message")
    if not isinstance(message, str) or not message.strip():
        return jsonify({"error": "message is required"}), 400
    message = message.strip()
    if len(message) > AGENT_CHAT_MAX_MESSAGE_CHARS:
        return jsonify({"error": "message exceeds 2000 characters"}), 400

    app_name, error = _select_app(str(body.get("app", "")).strip())
    if error:
        return error

    org = connected_org(g.workspace_id)
    history = _agent_chat_history(body.get("history"))
    question = "\n".join([*history, f"user: {message}"])
    try:
        text = build_context(g.workspace_id, app_name, question=question, org=org)
    except (ValueError, RuntimeError):
        return jsonify({"error": "could not assemble app context"}), 503

    if agent == "diagnoser":
        url = BUGGLE_DIAGNOSER_URL
        payload = {"text": text}
        timeout = (5, 120)
    else:
        url = BUGGLE_BLOGGER_URL
        payload = {"text": text}
        latest = observability.latest_summary(g.workspace_id, app_name, org=org)
        if latest:
            diagnosis = f"Health: {latest.health or 'unknown'}. {latest.title}: {latest.what_happened}"
            payload["diagnosis"] = diagnosis[:500]
        timeout = (5, 60)

    try:
        response = requests.post(url, json=payload, timeout=timeout)
    except requests.Timeout:
        current_app.logger.warning("Agent chat timed out agent=%s app=%s org=%s", agent, app_name, org)
        message = f"The {agent.title()} agent took too long to respond. Please try again."
        return jsonify({"agent": agent, "app": app_name, "error": "agent_timeout", "message": message}), 504
    except requests.RequestException as exc:
        current_app.logger.warning(
            "Agent chat request failed agent=%s app=%s org=%s error=%s",
            agent,
            app_name,
            org,
            str(exc)[:500],
        )
        message = f"The {agent.title()} agent is unavailable right now. Please try again."
        return jsonify({"agent": agent, "app": app_name, "error": "agent_unavailable", "message": message}), 502
    try:
        result = response.json()
    except ValueError:
        result = {"raw": response.text[:5000]}
    if not isinstance(result, dict):
        result = {"raw": result}
    if not response.ok:
        current_app.logger.warning(
            "Agent chat returned HTTP error agent=%s app=%s org=%s status=%s",
            agent,
            app_name,
            org,
            response.status_code,
        )
        message = _agent_reply_message(agent, result)
        if not message or "no readable" in message.lower():
            message = f"The {agent.title()} agent returned HTTP {response.status_code}. Please try again."
        return jsonify({
            "agent": agent,
            "app": app_name,
            "error": f"{agent} agent request failed",
            "upstreamStatus": response.status_code,
            "message": message,
            "reply": result,
        }), 502
    return jsonify({
        "agent": agent,
        "app": app_name,
        "message": _agent_reply_message(agent, result),
        "reply": result,
    })


@bp.post("/api/chat")
def chat():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "body must be JSON"}), 400
    question = str(body.get("question", "")).strip()[:2000]
    if not question:
        return jsonify({"error": "question is required"}), 400
    app_name, error = _select_app(str(body.get("app", "")).strip())
    if error:
        return error
    question_hash = hashlib.sha256(" ".join(question.lower().split()).encode()).hexdigest()
    try:
        cached = observability.cached_chat_answer(
            g.workspace_id, app_name, question_hash, time.time() - 600
        )
        if cached:
            return jsonify({"status": "completed", "cached": True, "app": app_name, "answer": cached})
        observability.add_chat_message(
            g.workspace_id, app_name, "user", question, question_hash=question_hash
        )
        job_id = _enqueue("chat", app_name, question=question, questionHash=question_hash)
    except RedisUnavailable:
        return jsonify({"error": "chat worker queue is unavailable"}), 503
    return jsonify({"status": "queued", "jobId": job_id}), 202


@bp.get("/api/chat/<job_id>")
def chat_status(job_id):
    try:
        job = redis.get_job(job_id)
    except RedisUnavailable:
        return jsonify({"error": "chat worker queue is unavailable"}), 503
    if not job or job.get("workspaceId") != g.workspace_id:
        return jsonify({"error": "job not found"}), 404
    return jsonify(job)


@bp.get("/api/summary")
@bp.get("/api/summary/<path_app>")
def summary(path_app=None):
    app_name, error = _select_app((path_app or request.args.get("app", "")).strip())
    if error:
        return error
    org = connected_org(g.workspace_id)
    row = observability.latest_summary(g.workspace_id, app_name, org=org)
    if row:
        result = {
            "app": app_name,
            "health": row.health or "unknown",
            "title": row.title or "Issue summary",
            "whatHappened": row.what_happened,
            "fix": row.fix,
            "createdAt": row.created_at,
        }
        return jsonify(result)
    return jsonify({
        "app": app_name,
        "health": "unknown",
        "title": "No diagnosis yet",
        "whatHappened": "No summary is available yet.",
        "fix": "Waiting for logs or a manual refresh.",
    })


@bp.get("/api/summary/history")
def summary_history():
    app_name, error = _select_app(request.args.get("app", "").strip())
    if error:
        return error
    org = connected_org(g.workspace_id)
    return jsonify({
        "app": app_name,
        "history": observability.summary_history(g.workspace_id, app_name, org=org),
    })


@bp.get("/api/blogger/drafts")
def blogger_drafts():
    app_name, error = _select_app(request.args.get("app", "").strip())
    if error:
        return error
    org = connected_org(g.workspace_id)
    return jsonify({
        "app": app_name,
        "drafts": blogger_repo.list_results(g.workspace_id, org, app_name),
    })


@bp.post("/api/summary/refresh")
def refresh_summary():
    body = request.get_json(silent=True) or {}
    app_name, error = _select_app(str(body.get("app", "")).strip())
    if error:
        return error
    try:
        org = connected_org(g.workspace_id)
        latest = observability.latest_summary(g.workspace_id, app_name, org=org)
        if latest and time.time() - latest.created_at < 120:
            result = {
                "app": app_name,
                "health": latest.health or "unknown",
                "title": latest.title or "Issue summary",
                "whatHappened": latest.what_happened,
                "fix": latest.fix,
                "createdAt": latest.created_at,
            }
            return jsonify({"status": "completed", "cached": True, **result})
        job_key = f"bugle:summary-job:{g.workspace_id}:{org}:{app_name}"
        existing_job_id = redis.get(job_key)
        if isinstance(existing_job_id, str):
            existing = redis.get_job(existing_job_id)
            if existing and existing.get("status") in {"queued", "running"}:
                return jsonify({"status": existing["status"], "jobId": existing_job_id}), 202
        job_id = _enqueue("summary", app_name)
        redis.set(job_key, job_id, ttl=120)
    except RedisUnavailable:
        return jsonify({"error": "summary worker queue is unavailable"}), 503
    return jsonify({"status": "queued", "jobId": job_id}), 202
