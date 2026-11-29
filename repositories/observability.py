"""Persistence for app snapshots, machine logs, and diagnosis history."""
import time
import uuid

from database import db
from models import App, Hit, LogEntry, Machine, Summary, WorkspaceHit


def sync_apps_and_machines(workspace_id, org, app_names, machines_by_app):
    now = time.time()
    for app_name in app_names:
        row = App.query.filter_by(workspace_id=workspace_id, org=org, name=app_name).first()
        if row is None:
            row = App(id=str(uuid.uuid4()), workspace_id=workspace_id, org=org, name=app_name)
            db.session.add(row)
        row.last_synced_at = now
        current_ids = set()
        for machine_data in machines_by_app.get(app_name, []):
            machine_id = str(machine_data.get("id", ""))
            if not machine_id:
                continue
            current_ids.add(machine_id)
            machine = Machine.query.filter_by(
                workspace_id=workspace_id, org=org, app_name=app_name, machine_id=machine_id
            ).first()
            if machine is None:
                machine = Machine(
                    id=str(uuid.uuid4()),
                    workspace_id=workspace_id,
                    org=org,
                    app_name=app_name,
                    machine_id=machine_id,
                )
                db.session.add(machine)
            machine.name = machine_data.get("name")
            machine.state = str(machine_data.get("state", "unknown"))
            machine.region = machine_data.get("region")
            machine.updated_at = now
        stale = Machine.query.filter_by(workspace_id=workspace_id, org=org, app_name=app_name)
        if current_ids:
            stale = stale.filter(~Machine.machine_id.in_(current_ids))
        stale.delete(synchronize_session=False)
    stale_apps = App.query.filter_by(workspace_id=workspace_id, org=org)
    if app_names:
        stale_apps = stale_apps.filter(~App.name.in_(app_names))
    stale_apps.delete(synchronize_session=False)
    db.session.commit()


def list_app_snapshots(workspace_id, app_name=None, org=None):
    query = App.query.filter_by(workspace_id=workspace_id)
    if org is not None:
        query = query.filter_by(org=org)
    if app_name:
        query = query.filter_by(name=app_name)
    output = []
    for app in query.order_by(App.name).all():
        machines = Machine.query.filter_by(
            workspace_id=workspace_id, org=app.org, app_name=app.name
        ).order_by(Machine.machine_id).all()
        output.append({
            "name": app.name,
            "machines": [
                {"id": item.machine_id, "name": item.name, "state": item.state, "region": item.region}
                for item in machines
            ],
        })
    return output


def app_snapshot(workspace_id, app_name, org=None):
    apps = list_app_snapshots(workspace_id, app_name, org=org)
    return apps[0] if apps else {"name": app_name, "machines": []}


def insert_log(workspace_id, app_name, timestamp, level, message, fingerprint,
               instance=None, raw_json=None, org=None, commit=True):
    row = LogEntry.query.filter_by(
        workspace_id=workspace_id, app_name=app_name, org=org, fingerprint=fingerprint
    ).first()
    if row:
        return False
    db.session.add(LogEntry(
        id=str(uuid.uuid4()),
        workspace_id=workspace_id,
        app_name=app_name,
        org=org,
        instance=instance,
        timestamp=timestamp,
        level=level,
        message=message,
        fingerprint=fingerprint,
        raw_json=raw_json,
    ))
    if commit:
        db.session.commit()
    return True


def commit():
    db.session.commit()


def latest_logs(workspace_id, app_name, limit=100, org=None):
    query = LogEntry.query.filter_by(workspace_id=workspace_id, app_name=app_name)
    if org is not None:
        query = query.filter_by(org=org)
    rows = query.order_by(LogEntry.timestamp.desc()).limit(limit).all()
    return [
        {"timestamp": row.timestamp, "level": row.level, "message": row.message, "instance": row.instance}
        for row in rows
    ]


def save_summary(workspace_id, app_name, what_happened, fix, org=None,
                 health="unknown", title="Issue summary", diagnosis=None):
    row = Summary(
        id=str(uuid.uuid4()),
        workspace_id=workspace_id,
        app_name=app_name,
        org=org,
        health=health,
        title=title[:160] or "Issue summary",
        diagnosis=diagnosis,
        what_happened=what_happened,
        fix=fix,
        created_at=time.time(),
    )
    db.session.add(row)
    db.session.commit()
    return summary_dict(row)


def summary_dict(row):
    result = {
        "app": row.app_name,
        "health": row.health or "unknown",
        "title": row.title or "Issue summary",
        "whatHappened": row.what_happened,
        "fix": row.fix,
        "createdAt": row.created_at,
    }
    return result


def latest_summary(workspace_id, app_name, org=None):
    query = Summary.query.filter_by(workspace_id=workspace_id, app_name=app_name)
    if org is not None:
        query = query.filter_by(org=org)
    return query.order_by(Summary.created_at.desc()).first()


def summary_history(workspace_id, app_name, org=None, limit=50):
    query = Summary.query.filter_by(workspace_id=workspace_id, app_name=app_name)
    if org is not None:
        query = query.filter_by(org=org)
    rows = query.order_by(Summary.created_at.desc()).limit(limit).all()
    return [summary_dict(row) for row in rows]


def purge_expired_data(now=None):
    now = now or time.time()
    Hit.query.filter(Hit.at < now - 30 * 86400).delete(synchronize_session=False)
    WorkspaceHit.query.filter(WorkspaceHit.at < now - 30 * 86400).delete(synchronize_session=False)
    LogEntry.query.filter(LogEntry.timestamp < now - 7 * 86400).delete(synchronize_session=False)
    db.session.commit()
