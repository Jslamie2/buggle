"""Redis-backed Claude jobs, Fly log polling, and scheduled retention cleanup."""
import hashlib
import json
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote
import requests
from flask import current_app

from claude_call import ClaudeCallError, call_claude
from bugle.context_builder import build_context
from bugle.events import EventEnvelope
from bugle.integrations.redis_rest import RedisUnavailable, redis
from bugle.services import FLY_API, MACHINES_API, fly_app_names, fly_get, get_machines
from config import BUGGLE_BLOGGER_URL, BUGGLE_DIAGNOSER_URL, DEFAULT_ORG, PROM_METRIC
from repositories import blogger as blogger_repo
from repositories import fly_connections, observability
from repositories import telemetry

_LOG_SECRET = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+|((?:api[_-]?key|token|password|secret)\s*[:=]\s*)[^\s,;]+")
_STARTED = set()
_START_LOCK = threading.Lock()
_JOB_WAKE = threading.Event()
_BLOGGER_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="bugle-blogger")
_BLOGGER_LOCK = threading.Lock()
_BLOGGER_LAST_CALL = {}
_BLOGGER_IN_FLIGHT = set()


def notify_job_queued():
    """Wake the local queue consumer after pushing a job to Redis."""
    _JOB_WAKE.set()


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


def _persist_logs(workspace_id, org, app_name, payload):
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
        raw_timestamp = attributes.get("timestamp", item.get("timestamp"))
        identity_time = f"{timestamp:.6f}" if raw_timestamp else "missing-time"
        fingerprint = hashlib.sha256(
            f"{org}\n{identity_time}\n{instance or ''}\n{level}\n{message}".encode()
        ).hexdigest()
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
            org=org,
        ):
            persisted += 1
    if persisted:
        _queue_live_summary(workspace_id, org, app_name)
    return persisted


def _queue_live_summary(workspace_id, org, app_name):
    """Queue a fresh diagnosis on log updates, with a brief per-app cooldown."""
    if not redis.available:
        return
    key = f"bugle:auto-summary:{workspace_id}:{org}:{app_name}"
    cooldown_key = f"bugle:auto-summary-cooldown:{workspace_id}:{org}:{app_name}"
    job_id = str(uuid.uuid4())
    try:
        if redis.set(cooldown_key, job_id, ttl=10, only_if_absent=True) != "OK":
            return
        if redis.set(key, job_id, ttl=180, only_if_absent=True) != "OK":
            return
        job = {
            "jobId": job_id,
            "kind": "summary",
            "workspaceId": workspace_id,
            "org": org,
            "app": app_name,
            "trigger": "logs",
        }
        redis.set_job(job_id, {"status": "queued", "workspaceId": workspace_id, "org": org, "app": app_name})
        redis.push("bugle:chat:queue", job)
        notify_job_queued()
    except RedisUnavailable:
        try:
            redis.release_lock(key, job_id)
        except RedisUnavailable:
            pass


def _blogger_text(logs):
    lines = []
    for item in reversed(logs):
        stamp = datetime.fromtimestamp(item["timestamp"], timezone.utc).isoformat()
        instance = f" instance={item['instance']}" if item.get("instance") else ""
        lines.append(f"{stamp} [{item['level']}]{instance} {item['message']}")
    return "\n".join(lines)[-60_000:]


def _call_blogger(app, workspace_id, org, app_name):
    key = (workspace_id, org, app_name)
    try:
        with app.app_context():
            logs = observability.latest_logs(
                workspace_id, app_name, limit=100, org=org
            )
            now = time.time()
            rate_data = telemetry.get_workspace_request_rates(
                workspace_id, now - 60, apps=[app_name], org=org
            )
            signals = {
                "requests_per_minute": rate_data["apps"].get(
                    app_name, {"user": 0, "browser": 0, "total": 0}
                ),
                "last_60_seconds": telemetry.hit_aggregates(
                    workspace_id, app_name, now - 60, org=org
                ),
                "last_hour": telemetry.hit_aggregates(
                    workspace_id, app_name, now - 3600, org=org
                ),
            }
            log_text = _blogger_text(logs)
            has_signals = any(
                signals[window]["count"]
                for window in ("last_60_seconds", "last_hour")
            ) or signals["requests_per_minute"]["total"] > 0
            if not log_text.strip() and not has_signals:
                return
            signal_text = json.dumps(signals, ensure_ascii=False, separators=(",", ":"))
            prefix = f"Request signals:\n{signal_text}\n\nRecent logs:\n"
            log_budget = max(0, 60_000 - len(prefix))
            text = prefix + log_text[-log_budget:] if log_budget else prefix[:60_000]
            body = {"text": text}
            summary = observability.latest_summary(workspace_id, app_name, org=org)
            if summary:
                diagnosis = summary.diagnosis or {}
                severity = diagnosis.get("severity") if isinstance(diagnosis, dict) else None
                diagnosis_text = " ".join(
                    part.strip()
                    for part in (
                        f"Health: {summary.health or 'unknown'}.",
                        f"Severity: {severity}." if isinstance(severity, str) and severity else "",
                        f"{summary.title}: {summary.what_happened}",
                    )
                    if part.strip()
                )
                body["diagnosis"] = diagnosis_text[:500]

            try:
                response = requests.post(
                    BUGGLE_BLOGGER_URL,
                    json=body,
                    timeout=(5, 60),
                )
                try:
                    result = response.json()
                except ValueError:
                    result = {"raw": response.text[:5000]}
                if not isinstance(result, dict):
                    result = {"raw": json.dumps(result, ensure_ascii=False)[:5000]}
                if not response.ok:
                    result = {
                        **result,
                        "requestError": f"Blogger agent returned HTTP {response.status_code}",
                    }
            except requests.RequestException as exc:
                result = {"requestError": str(exc)[:500]}

            blogger_repo.save_result(workspace_id, org, app_name, result)
            post = result.get("post")
            if result.get("blogworthy") is True and post:
                post_title = post.get("title") if isinstance(post, dict) else None
                app.logger.info(
                    "Blogger agent produced a post draft for app=%s org=%s title=%s state=%s",
                    app_name,
                    org,
                    post_title or "untitled",
                    result.get("state", "unknown"),
                )
            else:
                app.logger.info(
                    "Blogger agent returned no post draft for app=%s org=%s blogworthy=%s state=%s",
                    app_name,
                    org,
                    result.get("blogworthy", "unknown"),
                    result.get("state", "unknown"),
                )
    except Exception:
        app.logger.exception("Blogger agent call failed for %s", app_name)
    finally:
        with _BLOGGER_LOCK:
            _BLOGGER_IN_FLIGHT.discard(key)


def _maybe_queue_blogger(app, workspace_id, org, app_name):
    if app is None:
        return
    key = (workspace_id, org, app_name)
    now = time.monotonic()
    with _BLOGGER_LOCK:
        if key in _BLOGGER_IN_FLIGHT or now - _BLOGGER_LAST_CALL.get(key, 0) < 60:
            return
        _BLOGGER_IN_FLIGHT.add(key)
        _BLOGGER_LAST_CALL[key] = now
    try:
        _BLOGGER_EXECUTOR.submit(_call_blogger, app, workspace_id, org, app_name)
    except RuntimeError:
        with _BLOGGER_LOCK:
            _BLOGGER_IN_FLIGHT.discard(key)


def _sync_workspace(workspace_id, org, app=None):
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
            _persist_logs(workspace_id, org, app_name, payload)
            _maybe_queue_blogger(app, workspace_id, org, app_name)


def poll_fly_once(app=None):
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
            _sync_workspace(workspace_id, connection["org"], app=app)


def _read_claude_answer(prompt):
    # Respect BUGGLE_CLAUDE_TARGET so production can use the configured remote
    # executor instead of assuming a Claude CLI exists inside the Fly image.
    result = call_claude(prompt, timeout=120)
    text = result.get("result", "")
    if not isinstance(text, str):
        text = json.dumps(text, ensure_ascii=False)
    return text.strip()


def _diagnose_app(prompt):
    """Send current logs and telemetry context to the remote Buggle diagnoser."""
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("diagnosis input is empty")
    if len(prompt) > 60_000:
        raise ValueError("diagnosis input exceeds the endpoint's 60000 character limit")
    try:
        response = requests.post(
            BUGGLE_DIAGNOSER_URL,
            json={"text": prompt},
            timeout=(5, 120),
        )
    except requests.RequestException as exc:
        raise ClaudeCallError("Buggle diagnoser request failed") from exc
    if response.status_code != 200:
        detail = ""
        try:
            value = response.json()
            detail = str(value.get("error") or value.get("detail") or "") if isinstance(value, dict) else ""
        except ValueError:
            detail = response.text[:500]
        raise ClaudeCallError(f"Buggle diagnoser returned HTTP {response.status_code}: {detail[:500]}")
    try:
        result = response.json()
    except ValueError as exc:
        raise ClaudeCallError("Buggle diagnoser returned invalid JSON") from exc
    if not isinstance(result, dict):
        raise ClaudeCallError("Buggle diagnoser returned an invalid response")

    health = result.get("health", "unknown")
    if (
        not isinstance(health, str)
        or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{0,31}", health.strip())
    ):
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
            issue_text = issue.strip()
            issue_lines.append(issue_text)
            if not title:
                title = issue_text
        elif isinstance(issue, dict):
            label = (
                issue.get("title") or issue.get("name") or issue.get("summary")
                or issue.get("message") or issue.get("description")
            )
            if isinstance(label, str) and label.strip():
                issue_text = label.strip()
                issue_lines.append(issue_text)
                if not title:
                    title = issue_text
            else:
                issue_lines.append(json.dumps(issue, ensure_ascii=False)[:500])
    if not title:
        title = summary.splitlines()[0].strip()
    if len(title) > 160:
        title = title[:157].rstrip(" .") + "..."
    what_happened = f"Health: {health.lower()}. {summary}"
    if issue_lines:
        what_happened += " Issues: " + "; ".join(issue_lines)

    solution = result.get("solution", {})
    if not isinstance(solution, dict):
        solution = {}
    steps = solution.get("steps", [])
    if not isinstance(steps, list):
        steps = []
    fix_lines = []
    for step in steps[:20]:
        if isinstance(step, str) and step.strip():
            fix_lines.append(step.strip())
        elif isinstance(step, dict):
            step_text = step.get("description") or step.get("title") or step.get("text")
            if isinstance(step_text, str) and step_text.strip():
                fix_lines.append(step_text.strip())
    fix_lines = [f"{index}. {step}" for index, step in enumerate(fix_lines, 1)]
    prevention = solution.get("prevention", "")
    if isinstance(prevention, str) and prevention.strip():
        fix_lines.append("Prevention: " + prevention.strip())
    fix = "\n".join(fix_lines) or "No specific fix was identified from the available evidence."
    return health, title or "Issue summary", what_happened[:4000], fix[:4000], result


def process_job(job):
    job_id = job["jobId"]
    workspace_id = job["workspaceId"]
    app_name = job["app"]
    redis.set_job(job_id, {"status": "running", "workspaceId": workspace_id, "org": job.get("org"), "app": app_name})
    if job["kind"] == "chat":
        prompt = build_context(
            workspace_id, app_name, question=job["question"], org=job.get("org")
        )
        prompt += "\n\nAnswer the user's question clearly and stay within the evidence in this context."
    else:
        prompt = build_context(workspace_id, app_name, org=job.get("org"))
        prompt += (
            "\n\nDiagnose this app from the supplied context. Return JSON with "
            "health, summary, issues, and solution (steps and prevention). Use "
            "health=unknown when evidence is insufficient. Do not invent causes or fixes."
        )
    try:
        if job["kind"] == "chat":
            answer = _read_claude_answer(prompt)
            observability.add_chat_message(
                workspace_id,
                app_name,
                "assistant",
                answer,
                question_hash=job.get("questionHash"),
                job_id=job_id,
            )
            status = {"status": "completed", "workspaceId": workspace_id, "app": app_name, "answer": answer}
        else:
            health, title, what_happened, fix, diagnosis = _diagnose_app(prompt)
            org = job.get("org")
            saved = observability.save_summary(
                workspace_id, app_name, what_happened, fix, org=org,
                health=health, title=title, diagnosis=diagnosis,
            )
            incident = diagnosis.get("incident") if isinstance(diagnosis, dict) else None
            current_app.logger.info(
                "Diagnosis saved for app=%s org=%s health=%s title=%s incident_id=%s",
                app_name,
                org,
                health,
                title,
                incident.get("id", "unknown") if isinstance(incident, dict) else "none",
            )
            status = {"status": "completed", "workspaceId": workspace_id, "org": org, "app": app_name, **saved}
    except (ClaudeCallError, TimeoutError, OSError, ValueError):
        status = {"status": "failed", "workspaceId": workspace_id, "app": app_name, "error": "Claude could not complete this job."}
    except Exception:
        status = {"status": "failed", "workspaceId": workspace_id, "app": app_name, "error": "The job could not be completed."}
    finally:
        if job.get("trigger") == "logs" and job.get("org"):
            try:
                redis.release_lock(
                    f"bugle:auto-summary:{workspace_id}:{job['org']}:{app_name}",
                    job_id,
                )
            except RedisUnavailable:
                pass
    redis.set_job(job_id, status)
    return status


def _job_worker(app):
    while True:
        # Upstash REST has no blocking list pop; wait for local enqueue signals
        # and check Redis once a minute only as crash recovery.
        _JOB_WAKE.wait(timeout=60)
        _JOB_WAKE.clear()
        while True:
            try:
                job = redis.pop_oldest("bugle:chat:queue")
            except RedisUnavailable:
                break
            if job is None:
                break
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
        try:
            with app.app_context():
                poll_fly_once(app)
        except Exception:
            app.logger.exception("Fly log poll failed")
        finally:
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
        _JOB_WAKE.set()
    for target, name in (
        (_job_worker, "bugle-claude-worker"),
        (_log_poller, "bugle-fly-log-poller"),
        (_nightly_cleanup, "bugle-retention-cleanup"),
    ):
        threading.Thread(target=target, args=(app,), name=name, daemon=True).start()
