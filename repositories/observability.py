"""Persistence for app snapshots, machine logs, and diagnosis history."""
import time
import uuid

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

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
        if app_name not in machines_by_app:
            continue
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
    values = {
        "id": str(uuid.uuid4()),
        "workspace_id": workspace_id,
        "app_name": app_name,
        "org": org,
        "instance": instance,
        "timestamp": timestamp,
        "level": level,
        "message": message,
        "fingerprint": fingerprint,
        "raw_json": raw_json,
    }
    dialect = db.engine.dialect.name
    if dialect == "postgresql":
        statement = pg_insert(LogEntry).values(**values)
    elif dialect == "sqlite":
        statement = sqlite_insert(LogEntry).values(**values)
    else:
        existing = LogEntry.query.filter_by(
            workspace_id=workspace_id,
            app_name=app_name,
            fingerprint=fingerprint,
        ).first()
        if existing:
            return False
        db.session.add(LogEntry(**values))
        if commit:
            db.session.commit()
        return True

    # A preflight SELECT is not race-safe: another poller can insert after it.
    # Let the database's unique constraint choose the winner without aborting
    # the transaction used to persist the remaining fresh log batch.
    result = db.session.execute(
        statement.on_conflict_do_nothing(
            index_elements=["workspace_id", "app_name", "fingerprint"]
        )
    )
    inserted = result.rowcount == 1
    if commit:
        db.session.commit()
    return inserted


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
    return row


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
    return rows


def purge_expired_data(now=None):
    now = now or time.time()
    Hit.query.filter(Hit.at < now - 30 * 86400).delete(synchronize_session=False)
    WorkspaceHit.query.filter(WorkspaceHit.at < now - 30 * 86400).delete(synchronize_session=False)
    LogEntry.query.filter(LogEntry.timestamp < now - 7 * 86400).delete(synchronize_session=False)
    db.session.commit()
