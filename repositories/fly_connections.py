"""Encrypted Fly credential persistence operations."""
import time
from database import db
from models import (
    FlyConnection, Installation, WorkspaceActiveFlyOrganization,
    WorkspaceFlyConnection, WorkspaceFlyOrganization, WorkspaceInstallation,
)
from .base import _commit, _fernet


def get_workspace_connection(workspace_id):
    active = db.session.get(WorkspaceActiveFlyOrganization, workspace_id)
    if active:
        row = db.session.get(WorkspaceFlyOrganization, (workspace_id, active.org))
        if row:
            return {"org": row.org, "token": _fernet.decrypt(row.encrypted_token).decode()}
    row = WorkspaceFlyConnection.query.filter_by(workspace_id=workspace_id).first()
    if row:
        save_workspace_connection(workspace_id, row.org, _fernet.decrypt(row.encrypted_token).decode())
        return {"org": row.org, "token": _fernet.decrypt(row.encrypted_token).decode()}
    rows = WorkspaceFlyOrganization.query.filter_by(workspace_id=workspace_id).order_by(WorkspaceFlyOrganization.org).all()
    if not rows:
        return None
    set_active_workspace_org(workspace_id, rows[0].org)
    return {"org": rows[0].org, "token": _fernet.decrypt(rows[0].encrypted_token).decode()}


def get_workspace_org_connection(workspace_id, org):
    row = db.session.get(WorkspaceFlyOrganization, (workspace_id, org))
    if row:
        return {"org": row.org, "token": _fernet.decrypt(row.encrypted_token).decode()}
    legacy = db.session.get(WorkspaceFlyConnection, workspace_id)
    if legacy and legacy.org == org:
        return {"org": org, "token": _fernet.decrypt(legacy.encrypted_token).decode()}
    return None


def save_workspace_connection(workspace_id, org, token):
    previous_active = db.session.get(WorkspaceActiveFlyOrganization, workspace_id)
    previous_org = previous_active.org if previous_active else None
    row = db.session.get(WorkspaceFlyOrganization, (workspace_id, org))
    if row is None:
        row = WorkspaceFlyOrganization(workspace_id=workspace_id, org=org)
        db.session.add(row)
    row.encrypted_token = _fernet.encrypt(token.encode())
    row.created_at = time.time()
    active = db.session.get(WorkspaceActiveFlyOrganization, workspace_id)
    if active is None:
        db.session.add(WorkspaceActiveFlyOrganization(workspace_id=workspace_id, org=org))
    else:
        active.org = org
    # Keep the previous single-organization record as a migration source only.
    legacy = db.session.get(WorkspaceFlyConnection, workspace_id)
    if legacy:
        db.session.delete(legacy)
    if previous_org and previous_org != org:
        WorkspaceInstallation.query.filter_by(workspace_id=workspace_id).delete(
            synchronize_session=False
        )
    _commit()


def set_active_workspace_org(workspace_id, org):
    if not db.session.get(WorkspaceFlyOrganization, (workspace_id, org)):
        legacy = db.session.get(WorkspaceFlyConnection, workspace_id)
        if not legacy or legacy.org != org:
            return False
        save_workspace_connection(workspace_id, legacy.org, _fernet.decrypt(legacy.encrypted_token).decode())
    active = db.session.get(WorkspaceActiveFlyOrganization, workspace_id)
    if active is None:
        db.session.add(WorkspaceActiveFlyOrganization(workspace_id=workspace_id, org=org))
    else:
        active.org = org
    _commit()
    return True


def list_workspace_organizations(workspace_id):
    # Upgrade a legacy single-org row when a workspace first loads its org list.
    get_workspace_connection(workspace_id)
    active = db.session.get(WorkspaceActiveFlyOrganization, workspace_id)
    return [
        {"org": row.org, "active": bool(active and active.org == row.org)}
        for row in WorkspaceFlyOrganization.query.filter_by(workspace_id=workspace_id).order_by(WorkspaceFlyOrganization.org).all()
    ]


def delete_workspace_organization(workspace_id, org):
    row = db.session.get(WorkspaceFlyOrganization, (workspace_id, org))
    legacy = db.session.get(WorkspaceFlyConnection, workspace_id)
    if not row and not (legacy and legacy.org == org):
        return False
    if row:
        db.session.delete(row)
    if legacy and legacy.org == org:
        db.session.delete(legacy)
    WorkspaceInstallation.query.filter_by(workspace_id=workspace_id).delete(synchronize_session=False)
    active = db.session.get(WorkspaceActiveFlyOrganization, workspace_id)
    remaining = WorkspaceFlyOrganization.query.filter_by(workspace_id=workspace_id).order_by(WorkspaceFlyOrganization.org).all()
    if active and active.org == org:
        if remaining:
            active.org = remaining[0].org
        else:
            db.session.delete(active)
    _commit()
    return True


def delete_workspace_connection(workspace_id):
    WorkspaceFlyOrganization.query.filter_by(workspace_id=workspace_id).delete(synchronize_session=False)
    WorkspaceActiveFlyOrganization.query.filter_by(workspace_id=workspace_id).delete(synchronize_session=False)
    WorkspaceFlyConnection.query.filter_by(workspace_id=workspace_id).delete(
        synchronize_session=False
    )
    WorkspaceInstallation.query.filter_by(workspace_id=workspace_id).delete(
        synchronize_session=False
    )
    _commit()


def save_fly_connection(user_id, org, token):
    row = db.session.get(FlyConnection, user_id)
    if row and row.org != org:
        Installation.query.filter_by(user_id=user_id).delete(synchronize_session=False)
    if row is None:
        row = FlyConnection(user_id=user_id)
        db.session.add(row)
    row.org = org
    row.encrypted_token = _fernet.encrypt(token.encode())
    row.created_at = time.time()
    _commit()


def get_fly_connection(user_id):
    row = db.session.get(FlyConnection, user_id)
    return (
        {"org": row.org, "token": _fernet.decrypt(row.encrypted_token).decode()}
        if row
        else None
    )


def delete_fly_connection(user_id):
    FlyConnection.query.filter_by(user_id=user_id).delete(synchronize_session=False)
    Installation.query.filter_by(user_id=user_id).delete(synchronize_session=False)
    _commit()


def list_workspace_fly_connections():
    rows = WorkspaceFlyOrganization.query.order_by(WorkspaceFlyOrganization.workspace_id, WorkspaceFlyOrganization.org).all()
    items = [
        {
            "workspace_id": row.workspace_id,
            "org": row.org,
            "token": _fernet.decrypt(row.encrypted_token).decode(),
        }
        for row in rows
    ]
    covered = {item["workspace_id"] for item in items}
    for row in WorkspaceFlyConnection.query.order_by(WorkspaceFlyConnection.workspace_id).all():
        if row.workspace_id not in covered:
            items.append({"workspace_id": row.workspace_id, "org": row.org, "token": _fernet.decrypt(row.encrypted_token).decode()})
    return items
