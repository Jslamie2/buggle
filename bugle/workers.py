"""Log ingestion, diagnosis queueing, and retention cleanup."""
import hashlib
import json
import re
import threading
import time
import uuid
from datetime import datetime, timezone

import requests

from bugle.context_builder import build_context
from bugle.events import EventEnvelope
from bugle.integrations.redis_rest import RedisUnavailable, redis
from config import BUGGLE_DIAGNOSER_URL
from repositories import observability

_LOG_SECRET = re.compile(
    r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+|((?:api[_-]?key|token|password|secret)\s*[:=]\s*)[^\s,;]+"
)
_STARTED = set()
_START_LOCK = threading.Lock()
_JOB_WAKE = threading.Event()


def notify_job_queued():
    _JOB_WAKE.set()


def _clean_log(value):
    return _LOG_SECRET.sub(
        lambda match: (match.group(1) or "") + "[REDACTED]"
        if match.group(1)
        else match.group(2) + "[REDACTED]",
        str(value),
    )[:8000]


def _timestamp(value):
    if isinstance(value, (int, float)):
        return float(value)
    if not value:
        return time.time()
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return time.time()


def _log_entries(payload):
    if isinstance(payload, dict):
        values = payload.get("data", payload.get("logs", []))
    elif isinstance(payload, list):
        values = payload
    else:
        values = []
    return values if isinstance(values, list) else []


def _persist_logs(workspace_id, org, app_name, payload):
    inserted = 0
    for item in _log_entries(payload)[:300]:
        if not isinstance(item, dict):
            continue
        attributes = item.get("attributes", item)
        if not isinstance(attributes, dict):
            continue
        timestamp = _timestamp(attributes.get("timestamp", item.get("timestamp")))
        message = _clean_log(attributes.get("message", item.get("message", "")))
        level = str(attributes.get("level", attributes.get("severity", "info"))).lower()
        instance = attributes.get("instance", item.get("instance"))
        raw_timestamp = attributes.get("timestamp", item.get("timestamp"))
        identity_time = f"{timestamp:.6f}" if raw_timestamp else "missing-time"
        fingerprint = hashlib.sha256(
            f"{org}\n{identity_time}\n{instance or ''}\n{level}\n{message}".encode()
        ).hexdigest()
        envelope = EventEnvelope.from_log(app_name, timestamp, level, message, instance)
        if observability.insert_log(
            workspace_id, app_name, timestamp, envelope.severity,
            envelope.message, fingerprint, instance=instance,
            raw_json=envelope.to_dict(), org=org, commit=False,
        ):
            inserted += 1
    if inserted:
        observability.commit()
        _queue_live_summary(workspace_id, org, app_name)
    return inserted


def _queue_live_summary(workspace_id, org, app_name):
    if not redis.available:
        return
    key = f"bugle:diagnosis:{workspace_id}:{org}:{app_name}"
    cooldown_key = f"{key}:cooldown"
    job_id = str(uuid.uuid4())
    try:
        if redis.set(cooldown_key, job_id, ttl=10, only_if_absent=True) != "OK":
            return
        if redis.set(key, job_id, ttl=180, only_if_absent=True) != "OK":
            return
        redis.push(
            "bugle:diagnosis:queue",
            {"jobId": job_id, "workspaceId": workspace_id, "org": org, "app": app_name},
        )
        notify_job_queued()
    except RedisUnavailable:
        try:
            redis.release_lock(key, job_id)
        except RedisUnavailable:
            pass


def _diagnose_app(prompt):
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("diagnosis input is empty")
    try:
        response = requests.post(
            BUGGLE_DIAGNOSER_URL, json={"text": prompt[:60_000]}, timeout=(5, 120)
        )
    except requests.RequestException as exc:
        raise RuntimeError("Buggle diagnoser request failed") from exc
    if response.status_code != 200:
        raise RuntimeError(f"Buggle diagnoser returned HTTP {response.status_code}")
    try:
        result = response.json()
    except ValueError:
        result = {"health": "unknown", "summary": response.text[:4000]}
    if not isinstance(result, dict):
        result = {"health": "unknown", "summary": str(result)[:4000]}

    health = result.get("health", "unknown")
    if not isinstance(health, str) or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{0,31}", health.strip()):
        health = "unknown"
    else:
        health = health.strip().lower()
    summary = result.get("summary", "")
    if not isinstance(summary, str):
        summary = ""
    summary = summary.strip() or "The diagnoser returned no summary."
    title = result.get("summary_label", "")
    title = title.strip() if isinstance(title, str) else ""
    issues = result.get("issues", [])
    if not isinstance(issues, list):
        issues = []
    issue_lines = []
    for issue in issues[:20]:
        if isinstance(issue, str) and issue.strip():
            issue_lines.append(issue.strip())
            title = title or issue.strip()
        elif isinstance(issue, dict):
            label = issue.get("title") or issue.get("name") or issue.get("summary")
            if isinstance(label, str) and label.strip():
                issue_lines.append(label.strip())
                title = title or label.strip()
    title = title or summary.splitlines()[0].strip() or "Issue summary"
    title = title[:157].rstrip(" .") + "..." if len(title) > 160 else title
    what_happened = f"Health: {health}. {summary}"
    if issue_lines:
        what_happened += " Issues: " + "; ".join(issue_lines)

    solution = result.get("solution", {})
    if not isinstance(solution, dict):
        solution = {}
    steps = solution.get("steps", [])
    if not isinstance(steps, list):
        steps = []
    fix_lines = [
        f"{index}. {step.strip()}"
        for index, step in enumerate(
            [step for step in steps[:20] if isinstance(step, str) and step.strip()], 1
        )
    ]
    prevention = solution.get("prevention")
    if isinstance(prevention, str) and prevention.strip():
        fix_lines.append("Prevention: " + prevention.strip())
    fix = "\n".join(fix_lines) or "No specific fix was identified from the available evidence."
    return health, title, what_happened[:4000], fix[:4000], result


def process_job(job, app):
    workspace_id = job["workspaceId"]
    org = job["org"]
    app_name = job["app"]
    try:
        with app.app_context():
            prompt = build_context(workspace_id, app_name, org=org)
            prompt += (
                "\nDiagnose this Fly app from its recent logs and request signals. "
                "Return JSON with health, summary, issues, and solution steps. "
                "Use health=unknown if evidence is insufficient. Do not invent causes or fixes."
            )
            health, title, what_happened, fix, diagnosis = _diagnose_app(prompt)
            saved = observability.save_summary(
                workspace_id, app_name, what_happened, fix, org=org,
                health=health, title=title, diagnosis=diagnosis,
            )
            incident = diagnosis.get("incident")
            app.logger.info(
                "Diagnosis saved for app=%s org=%s health=%s title=%s incident_id=%s",
                app_name, org, health, title,
                incident.get("id", "unknown") if isinstance(incident, dict) else "none",
            )
            return saved
    except Exception:
        app.logger.exception("Diagnosis job failed app=%s org=%s", app_name, org)
    finally:
        try:
            redis.release_lock(
                f"bugle:diagnosis:{workspace_id}:{org}:{app_name}", job["jobId"]
            )
        except RedisUnavailable:
            pass
    return None


def _job_worker(app):
    while True:
        _JOB_WAKE.wait(timeout=60)
        _JOB_WAKE.clear()
        while True:
            try:
                job = redis.pop_oldest("bugle:diagnosis:queue")
            except RedisUnavailable:
                break
            if job is None:
                break
            process_job(job, app)
            try:
                from database import db
                db.session.remove()
            except Exception:
                pass


def _nightly_cleanup(app):
    last_run = None
    while True:
        now = datetime.now(timezone.utc)
        if now.hour == 3 and last_run != now.date():
            try:
                from database import db
                with app.app_context():
                    observability.purge_expired_data()
                db.session.remove()
                last_run = now.date()
            except Exception:
                app.logger.exception("Nightly retention cleanup failed")
        time.sleep(60)


def start_background_workers(app):
    with _START_LOCK:
        if id(app) in _STARTED:
            return
        _STARTED.add(id(app))
        _JOB_WAKE.set()
    for target, name in (
        (_job_worker, "bugle-diagnosis-worker"),
        (_nightly_cleanup, "bugle-retention-cleanup"),
    ):
        threading.Thread(target=target, args=(app,), name=name, daemon=True).start()
