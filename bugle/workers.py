"""Redis-backed Claude jobs, Fly log polling, and scheduled retention cleanup."""
import hashlib
import json
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import quote

from claude_call import ClaudeCallError, call_claude
from bugle.context_builder import build_context
from bugle.events import EventEnvelope
from bugle.integrations.redis_rest import RedisUnavailable, redis
from bugle.services import FLY_API, MACHINES_API, fly_app_names, fly_get, get_machines
from config import DEFAULT_APPS, DEFAULT_ORG, PROM_METRIC
from repositories import fly_connections, observability

_LOG_SECRET = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+|((?:api[_-]?key|token|password|secret)\s*[:=]\s*)[^\s,;]+")
_STARTED = set()
_START_LOCK = threading.Lock()


def _clean_log(value):
    return _LOG_SECRET.sub(lambda m: (m.group(1) or "") + "[REDACTED]" if m.group(1) else m.group(2) + "[REDACTED]", str(value))[:8000]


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


def _persist_logs(workspace_id, app_name, payload):
    persisted = 0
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
        fingerprint = hashlib.sha256(f"{timestamp:.6f}\n{message}".encode()).hexdigest()
        envelope = EventEnvelope.from_log(app_name, timestamp, level, message, instance)
        if observability.insert_log(
            workspace_id,
            app_name,
            timestamp,
            envelope.severity,
            envelope.message,
            fingerprint,
            instance=instance,
            raw_json=envelope.to_dict(),
        ):
            persisted += 1
        if redis.available:
            try:
                latest = redis.get(f"bugle:logs:{workspace_id}:{app_name}") or []
                latest = [envelope.to_dict(), *latest][:100]
                redis.set(f"bugle:logs:{workspace_id}:{app_name}", latest, ttl=60)
            except RedisUnavailable:
                pass
    return persisted


def _sync_workspace(workspace_id, org):
    status, apps, _error = fly_app_names(workspace_id, org)
    if status != 200:
        return
    machine_map = {}
    for app_name in apps:
        machine_status, machines = get_machines(workspace_id, app_name, org=org)
        machine_map[app_name] = machines if machine_status == 200 and isinstance(machines, list) else []
    observability.sync_apps_and_machines(workspace_id, apps, machine_map)
    for app_name in apps:
        status, payload = fly_get(
            workspace_id,
            FLY_API,
            f"/api/v1/apps/{quote(app_name, safe='')}/logs",
            params={"limit": 300},
            scheme="FlyV1",
            timeout=10,
            org=org,
        )
        if status == 200:
            _persist_logs(workspace_id, app_name, payload)


def poll_fly_once():
    # Snapshots/log storage is workspace-scoped, so poll the currently selected
    # organization only. Each org is refreshed immediately by dashboard APIs
    # when selected; polling every saved token would mix same-named apps/logs.
    workspace_ids = {
        item["workspace_id"]
        for item in fly_connections.list_workspace_fly_connections()
    }
    for workspace_id in workspace_ids:
        connection = fly_connections.get_workspace_connection(workspace_id)
        if connection:
            _sync_workspace(workspace_id, connection["org"])


def _read_claude_answer(prompt):
    result = call_claude(prompt, target="local", timeout=120)
    text = result.get("result", "")
    if not isinstance(text, str):
        text = json.dumps(text, ensure_ascii=False)
    return text.strip()


def _summary_result(answer):
    decoder = json.JSONDecoder()
    for index, char in enumerate(answer):
        if char != "{":
            continue
        try:
            value, _end = decoder.raw_decode(answer[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and "whatHappened" in value and "fix" in value:
            return str(value["whatHappened"])[:4000], str(value["fix"])[:4000]
    return "Claude did not return the required summary fields.", "Refresh the summary after checking the available logs and request data."


def process_job(job):
    job_id = job["jobId"]
    workspace_id = job["workspaceId"]
    app_name = job["app"]
    redis.set_job(job_id, {"status": "running", "workspaceId": workspace_id, "app": app_name})
    if job["kind"] == "chat":
        prompt = build_context(workspace_id, app_name, question=job["question"])
        prompt += "\n\nAnswer the user's question clearly and stay within the evidence in this context."
    else:
        prompt = build_context(workspace_id, app_name)
        prompt += "\n\nReturn only JSON with string fields whatHappened and fix. Keep both short and ground them in the supplied context."
    try:
        answer = _read_claude_answer(prompt)
        if job["kind"] == "chat":
            observability.add_chat_message(
                workspace_id,
                app_name,
                "assistant",
                answer,
                question_hash=job.get("questionHash"),
                job_id=job_id,
            )
            if job.get("questionHash"):
                redis.set(
                    f"bugle:chat-cache:{workspace_id}:{app_name}:{job['questionHash']}",
                    answer,
                    ttl=600,
                )
            status = {"status": "completed", "workspaceId": workspace_id, "app": app_name, "answer": answer}
        else:
            what_happened, fix = _summary_result(answer)
            saved = observability.save_summary(workspace_id, app_name, what_happened, fix)
            redis.set(f"bugle:summary:{workspace_id}:{app_name}", saved, ttl=120)
            status = {"status": "completed", "workspaceId": workspace_id, "app": app_name, **saved}
    except (ClaudeCallError, TimeoutError, OSError, ValueError):
        status = {"status": "failed", "workspaceId": workspace_id, "app": app_name, "error": "Claude could not complete this job."}
    except Exception:
        status = {"status": "failed", "workspaceId": workspace_id, "app": app_name, "error": "The job could not be completed."}
    redis.set_job(job_id, status)
    return status


def _job_worker(app):
    while True:
        job = None
        try:
            job = redis.pop_oldest("bugle:chat:queue")
        except RedisUnavailable:
            time.sleep(2)
        if job is None:
            time.sleep(0.5)
            continue
        try:
            with app.app_context():
                process_job(job)
        except Exception:
            try:
                redis.set_job(job["jobId"], {"status": "failed", "workspaceId": job.get("workspaceId"), "error": "The job could not be completed."})
            except RedisUnavailable:
                pass
        finally:
            try:
                from database import db
                db.session.remove()
            except Exception:
                pass


def _log_poller(app):
    while True:
        lock_value = str(uuid.uuid4())
        acquired = False
        try:
            if redis.available:
                acquired = redis.set("bugle:poller:lock", lock_value, ttl=15, only_if_absent=True) == "OK"
            else:
                acquired = True
            if acquired:
                with app.app_context():
                    poll_fly_once()
        except Exception:
            app.logger.exception("Fly log poll failed")
        finally:
            if acquired and redis.available:
                try:
                    redis.release_lock("bugle:poller:lock", lock_value)
                except RedisUnavailable:
                    pass
            try:
                from database import db
                db.session.remove()
            except Exception:
                pass
        time.sleep(5)


def _nightly_cleanup(app):
    last_run = None
    while True:
        now = datetime.now(timezone.utc)
        if now.hour == 3 and last_run != now.date():
            try:
                from database import db
                from repositories.observability import purge_expired_data
                with app.app_context():
                    purge_expired_data()
                db.session.remove()
                last_run = now.date()
            except Exception:
                app.logger.exception("Nightly retention cleanup failed")
        time.sleep(60)


def start_background_workers(app):
    with _START_LOCK:
        marker = id(app)
        if marker in _STARTED:
            return
        _STARTED.add(marker)
    for target, name in (
        (_job_worker, "bugle-claude-worker"),
        (_log_poller, "bugle-fly-log-poller"),
        (_nightly_cleanup, "bugle-retention-cleanup"),
    ):
        threading.Thread(target=target, args=(app,), name=name, daemon=True).start()
