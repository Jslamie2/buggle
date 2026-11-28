"""Persistence operations for app snapshots, Fly logs, summaries, and chat."""
import time
import uuid

from database import db
from models import App, BloggerDraft, ChatMessage, FixProposal, Hit, LogEntry, Machine, Summary, UserSession, WorkspaceHit
from .base import _commit


def sync_apps_and_machines(workspace_id, app_names, machines_by_app):
    now = time.time()
    for app_name in app_names:
        row = App.query.filter_by(workspace_id=workspace_id, name=app_name).first()
        if row is None:
            row = App(id=str(uuid.uuid4()), workspace_id=workspace_id, name=app_name)
            db.session.add(row)
        row.last_synced_at = now
        current_ids = set()
        for machine_data in machines_by_app.get(app_name, []):
            machine_id = str(machine_data.get("id", ""))
            if not machine_id:
                continue
            current_ids.add(machine_id)
            machine = Machine.query.filter_by(
                workspace_id=workspace_id, app_name=app_name, machine_id=machine_id
            ).first()
            if machine is None:
                machine = Machine(
                    id=str(uuid.uuid4()),
                    workspace_id=workspace_id,
                    app_name=app_name,
                    machine_id=machine_id,
                )
                db.session.add(machine)
            machine.name = machine_data.get("name")
            machine.state = str(machine_data.get("state", "unknown"))
            machine.region = machine_data.get("region")
            machine.updated_at = now
        stale_machines = Machine.query.filter_by(
            workspace_id=workspace_id, app_name=app_name
        )
        if current_ids:
            stale_machines = stale_machines.filter(~Machine.machine_id.in_(current_ids))
        stale_machines.delete(synchronize_session=False)
    stale_apps = App.query.filter_by(workspace_id=workspace_id)
    if app_names:
        stale_apps = stale_apps.filter(~App.name.in_(app_names))
    stale_apps.delete(synchronize_session=False)
    _commit()


def list_app_snapshots(workspace_id, app_name=None):
    query = App.query.filter_by(workspace_id=workspace_id)
    if app_name:
        query = query.filter_by(name=app_name)
    apps = query.order_by(App.name).all()
    output = []
    for app in apps:
        machines = Machine.query.filter_by(
            workspace_id=workspace_id, app_name=app.name
        ).order_by(Machine.machine_id).all()
        output.append(
            {
                "name": app.name,
                "repo_full_name": app.repo_full_name,
                "default_branch": app.default_branch,
                "machines": [
                    {
                        "id": machine.machine_id,
                        "name": machine.name,
                        "state": machine.state,
                        "region": machine.region,
                    }
                    for machine in machines
                ],
            }
        )
    return output


def insert_log(workspace_id, app_name, timestamp, level, message, fingerprint, instance=None, raw_json=None, org=None):
    row = LogEntry.query.filter_by(
        workspace_id=workspace_id, app_name=app_name, org=org, fingerprint=fingerprint
    ).first()
    if row:
        return False
    db.session.add(
        LogEntry(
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
        )
    )
    _commit()
    return True


def recent_logs(workspace_id, app_name, instance=None, limit=200):
    query = LogEntry.query.filter_by(workspace_id=workspace_id, app_name=app_name)
    if instance:
        query = query.filter_by(instance=instance)
    rows = query.order_by(LogEntry.timestamp.desc()).limit(limit).all()
    return [
        {
            "attributes": {
                "timestamp": row.timestamp,
                "level": row.level,
                "message": row.message,
                "instance": row.instance,
            }
        }
        for row in reversed(rows)
    ]


def latest_logs(workspace_id, app_name, limit=100, org=None):
    query = LogEntry.query.filter_by(workspace_id=workspace_id, app_name=app_name)
    if org is not None:
        query = query.filter_by(org=org)
    rows = query.order_by(
        LogEntry.timestamp.desc()
    ).limit(limit).all()
    return [
        {
            "timestamp": row.timestamp,
            "level": row.level,
            "message": row.message,
            "instance": row.instance,
        }
        for row in rows
    ]


def save_summary(
    workspace_id, app_name, what_happened, fix, org=None, health="unknown",
    title="Issue summary", diagnosis=None,
):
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
    _commit()
    return summary_dict(row)


def summary_dict(row):
    return {
        "app": row.app_name,
        "health": row.health or "unknown",
        "title": row.title or "Issue summary",
        "whatHappened": row.what_happened,
        "fix": row.fix,
        "createdAt": row.created_at,
    }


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


def add_chat_message(workspace_id, app_name, role, content, question_hash=None, job_id=None):
    row = ChatMessage(
        id=str(uuid.uuid4()),
        workspace_id=workspace_id,
        app_name=app_name,
        role=role,
        content=content,
        question_hash=question_hash,
        job_id=job_id,
        created_at=time.time(),
    )
    db.session.add(row)
    _commit()
    return row


def chat_history(workspace_id, app_name, limit=6):
    rows = ChatMessage.query.filter_by(workspace_id=workspace_id, app_name=app_name).order_by(
        ChatMessage.created_at.desc()
    ).limit(limit).all()
    return [{"role": row.role, "content": row.content} for row in reversed(rows)]


def cached_chat_answer(workspace_id, app_name, question_hash, newer_than):
    row = ChatMessage.query.filter_by(
        workspace_id=workspace_id,
        app_name=app_name,
        role="assistant",
        question_hash=question_hash,
    ).filter(ChatMessage.created_at >= newer_than).order_by(ChatMessage.created_at.desc()).first()
    return row.content if row else None


def create_fix_proposal(workspace_id, data):
    row = FixProposal(
        id=str(uuid.uuid4()),
        workspace_id=workspace_id,
        app_name=data["app"],
        repo_full_name=data["repo"],
        pull_number=int(data["pullNumber"]),
        pull_url=data["pullUrl"],
        title=data["title"],
        description=data["description"],
        head_branch=data["headBranch"],
        base_branch=data["baseBranch"],
        labels=data.get("labels", []),
        state="open",
        created_at=time.time(),
    )
    db.session.add(row)
    _commit()
    return fix_dict(row)


def fix_dict(row):
    return {
        "id": row.id,
        "app": row.app_name,
        "repo": row.repo_full_name,
        "pullNumber": row.pull_number,
        "pullUrl": row.pull_url,
        "title": row.title,
        "description": row.description,
        "headBranch": row.head_branch,
        "baseBranch": row.base_branch,
        "labels": row.labels or [],
        "state": row.state,
        "createdAt": row.created_at,
        "reviewedAt": row.reviewed_at,
    }


def list_fix_proposals(workspace_id, open_only=False):
    query = FixProposal.query.filter_by(workspace_id=workspace_id)
    if open_only:
        query = query.filter_by(state="open")
    return [fix_dict(row) for row in query.order_by(FixProposal.created_at.desc()).all()]


def get_fix_proposal(workspace_id, proposal_id):
    row = FixProposal.query.filter_by(workspace_id=workspace_id, id=proposal_id).first()
    return row


def decide_fix_proposal(row, state):
    row.state = state
    row.reviewed_at = time.time()
    _commit()
    return fix_dict(row)


def purge_expired_data(now=None):
    now = now or time.time()
    Hit.query.filter(Hit.at < now - 30 * 86400).delete(synchronize_session=False)
    WorkspaceHit.query.filter(WorkspaceHit.at < now - 30 * 86400).delete(synchronize_session=False)
    LogEntry.query.filter(LogEntry.timestamp < now - 7 * 86400).delete(synchronize_session=False)
    ChatMessage.query.filter(ChatMessage.created_at < now - 90 * 86400).delete(synchronize_session=False)
    BloggerDraft.query.filter(BloggerDraft.created_at < now - 90 * 86400).delete(synchronize_session=False)
    UserSession.query.filter(UserSession.expires_at < now).delete(synchronize_session=False)
    _commit()
