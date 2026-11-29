"""Persist fresh logs and schedule bounded background retention work."""

import hashlib
import re
import threading
import time
from urllib.parse import quote
from datetime import datetime, timezone

from flask import current_app

from bugle.events import EventEnvelope
from bugle.integrations.redis_rest import RedisUnavailable, redis
from bugle.services import FLY_API, MACHINES_API, decrypt_fly_token, fly_get
from config import LOG_POLL_SECONDS
from database import db
from models import WorkspaceFlyOrganization
from repositories import observability

_LOG_SECRET = re.compile(
    r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+|((?:api[_-]?key|token|password|secret)\s*[:=]\s*)[^\s,;]+"
)
_STARTED = set()
_START_LOCK = threading.Lock()


def _clean_log(value):
    """Redact common credential patterns before persistence or caching."""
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
    """Store deduplicated logs, cache recent lines, then notify the Sprite worker."""
    inserted = 0
    recent = []
    for item in _log_entries(payload)[:300]:
        if not isinstance(item, dict):
            continue
        attributes = item.get("attributes", item)
        if not isinstance(attributes, dict):
            continue

        timestamp_value = attributes.get("timestamp", item.get("timestamp"))
        timestamp = _timestamp(timestamp_value)
        message = _clean_log(attributes.get("message", item.get("message", "")))
        level = str(attributes.get("level", attributes.get("severity", "info"))).lower()
        instance = attributes.get("instance", item.get("instance"))
        identity_time = f"{timestamp:.6f}" if timestamp_value else "missing-time"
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
            commit=False,
        ):
            inserted += 1
            recent.append(envelope.to_dict())

    if not inserted:
        return 0

    observability.commit()
    try:
        redis.cache_logs(workspace_id, org, app_name, recent)
    except RedisUnavailable:
        current_app.logger.warning(
            "Log rows stored in SQL but Redis cache update failed app=%s org=%s",
            app_name,
            org,
        )
        pass  # SQL is durable; the Redis copy is only a hot cache.
    try:
        redis.enqueue_pipeline(workspace_id, org, app_name, "new_logs")
    except RedisUnavailable:
        # Preserve fresh logs even when the shared Sprite queue is unavailable.
        current_app.logger.warning(
            "New logs stored but Sprite pipeline enqueue failed app=%s org=%s",
            app_name,
            org,
        )
    return inserted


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


def _poll_saved_org_logs(app):
    """Fetch recent logs for every org with a saved, encrypted Fly token."""
    while True:
        try:
            with app.app_context():
                mappings = db.session.query(
                    WorkspaceFlyOrganization.workspace_id,
                    WorkspaceFlyOrganization.org,
                    WorkspaceFlyOrganization.encrypted_token,
                ).filter(
                    WorkspaceFlyOrganization.encrypted_token.isnot(None),
                    WorkspaceFlyOrganization.encrypted_token != "",
                ).all()
                for workspace_id, org, encrypted_token in mappings:
                    try:
                        token = decrypt_fly_token(encrypted_token)
                        status, payload = fly_get(
                            workspace_id,
                            MACHINES_API,
                            "/v1/apps",
                            params={"org_slug": org},
                            org=org,
                            token=token,
                        )
                        if status != 200 or not isinstance(payload, dict):
                            app.logger.warning(
                                "Saved-org app poll failed org=%s status=%s",
                                org,
                                status,
                            )
                            continue
                        apps = payload.get("apps", [])
                        app_names = sorted(
                            item["name"] for item in apps
                            if isinstance(item, dict) and item.get("name")
                        )
                        machines_by_app = {}
                        for app_name in app_names:
                            machine_status, machines = fly_get(
                                workspace_id,
                                MACHINES_API,
                                f"/v1/apps/{quote(app_name, safe='')}/machines",
                                org=org,
                                token=token,
                            )
                            if machine_status == 200 and isinstance(machines, list):
                                machines_by_app[app_name] = [
                                    {
                                        key: machine.get(key)
                                        for key in ("id", "name", "state", "region")
                                    }
                                    for machine in machines
                                    if isinstance(machine, dict)
                                ]
                            log_status, log_payload = fly_get(
                                workspace_id,
                                FLY_API,
                                f"/api/v1/apps/{quote(app_name, safe='')}/logs",
                                params={"limit": 100},
                                scheme="FlyV1",
                                timeout=15,
                                org=org,
                                token=token,
                            )
                            if log_status == 200:
                                _persist_logs(
                                    workspace_id,
                                    org,
                                    app_name,
                                    log_payload,
                                )
                            else:
                                app.logger.warning(
                                    "Saved-org log poll failed app=%s org=%s status=%s",
                                    app_name,
                                    org,
                                    log_status,
                                )
                        observability.sync_apps_and_machines(
                            workspace_id,
                            org,
                            app_names,
                            machines_by_app,
                        )
                    except Exception:
                        app.logger.exception(
                            "Saved-org polling failed org=%s", org
                        )
                    finally:
                        db.session.remove()
        except Exception:
            app.logger.exception("Saved-org log poller failed")
        time.sleep(LOG_POLL_SECONDS)


def start_background_workers(app):
    """Start Fly log polling and retention; Sprite consumes queued pipeline jobs."""
    with _START_LOCK:
        if id(app) in _STARTED:
            return
        _STARTED.add(id(app))
    for target, name in (
        (_nightly_cleanup, "bugle-retention-cleanup"),
        (_poll_saved_org_logs, "bugle-saved-org-log-poller"),
    ):
        threading.Thread(target=target, args=(app,), name=name, daemon=True).start()
