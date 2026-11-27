"""Asynchronous Claude chat and cached summary API."""
import hashlib
import time
import uuid
import time

from flask import Blueprint, g, jsonify, request

from bugle.integrations.redis_rest import RedisUnavailable, redis
from repositories import observability

bp = Blueprint("intelligence", __name__)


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
    job = {"jobId": job_id, "kind": kind, "workspaceId": g.workspace_id, "app": app_name, **fields}
    redis.set_job(job_id, {"status": "queued", "workspaceId": g.workspace_id, "app": app_name})
    redis.push("bugle:chat:queue", job)
    return job_id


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
    cache_key = f"bugle:chat-cache:{g.workspace_id}:{app_name}:{question_hash}"
    try:
        cached = redis.get(cache_key)
        if isinstance(cached, str) and cached:
            return jsonify({"status": "completed", "cached": True, "app": app_name, "answer": cached})
        cached = observability.cached_chat_answer(
            g.workspace_id, app_name, question_hash, time.time() - 600
        )
        if cached:
            redis.set(cache_key, cached, ttl=600)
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
    try:
        cached = redis.get(f"bugle:summary:{g.workspace_id}:{app_name}")
        if isinstance(cached, dict):
            return jsonify({"whatHappened": cached.get("whatHappened", ""), "fix": cached.get("fix", "")})
    except RedisUnavailable:
        pass
    row = observability.latest_summary(g.workspace_id, app_name)
    if row:
        result = {"whatHappened": row.what_happened, "fix": row.fix}
        try:
            redis.set(f"bugle:summary:{g.workspace_id}:{app_name}", result, ttl=120)
        except RedisUnavailable:
            pass
        return jsonify(result)
    return jsonify({"whatHappened": "No summary is available yet.", "fix": "Request a refresh to generate one."})


@bp.post("/api/summary/refresh")
def refresh_summary():
    body = request.get_json(silent=True) or {}
    app_name, error = _select_app(str(body.get("app", "")).strip())
    if error:
        return error
    try:
        cache_key = f"bugle:summary:{g.workspace_id}:{app_name}"
        cached = redis.get(cache_key)
        if isinstance(cached, dict):
            return jsonify({"status": "completed", "cached": True, **cached})
        latest = observability.latest_summary(g.workspace_id, app_name)
        if latest and time.time() - latest.created_at < 120:
            result = {
                "app": app_name,
                "whatHappened": latest.what_happened,
                "fix": latest.fix,
                "createdAt": latest.created_at,
            }
            redis.set(cache_key, result, ttl=120)
            return jsonify({"status": "completed", "cached": True, **result})
        job_key = f"bugle:summary-job:{g.workspace_id}:{app_name}"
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
