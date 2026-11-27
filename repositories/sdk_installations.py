"""SDK installation-key persistence operations."""
import hashlib
import time
import uuid
from database import db
from models import Installation, WorkspaceInstallation
from .base import _commit


def save_workspace_installation(workspace_id, app, token):
    row = WorkspaceInstallation.query.filter_by(
        workspace_id=workspace_id, app=app
    ).first()
    if row is None:
        row = WorkspaceInstallation(
            id=str(uuid.uuid4()), workspace_id=workspace_id, app=app
        )
        db.session.add(row)
    row.token_hash = hashlib.sha256(token.encode()).hexdigest()
    row.token_prefix = token[:10]
    row.created_at = time.time()
    _commit()


def find_workspace_installation(token):
    row = WorkspaceInstallation.query.filter_by(
        token_hash=hashlib.sha256(token.encode()).hexdigest()
    ).first()
    return (
        {"id": row.id, "workspace_id": row.workspace_id, "app": row.app}
        if row
        else None
    )


def list_workspace_installations(workspace_id):
    rows = (
        WorkspaceInstallation.query.filter_by(workspace_id=workspace_id)
        .order_by(WorkspaceInstallation.app)
        .all()
    )
    return [
        {
            "id": r.id,
            "app": r.app,
            "token_prefix": r.token_prefix,
            "created_at": r.created_at,
        }
        for r in rows
    ]


def delete_workspace_installation(workspace_id, app):
    WorkspaceInstallation.query.filter_by(workspace_id=workspace_id, app=app).delete(
        synchronize_session=False
    )
    _commit()


def save_installation(user_id, app, token):
    row = Installation.query.filter_by(user_id=user_id, app=app).first()
    if row is None:
        row = Installation(id=str(uuid.uuid4()), user_id=user_id, app=app)
        db.session.add(row)
    row.token_hash = hashlib.sha256(token.encode()).hexdigest()
    row.token_prefix = token[:10]
    row.created_at = time.time()
    _commit()
    return row.id


def find_installation(token):
    row = Installation.query.filter_by(
        token_hash=hashlib.sha256(token.encode()).hexdigest()
    ).first()
    return {"id": row.id, "user_id": row.user_id, "app": row.app} if row else None


def list_installations(user_id):
    return [
        {
            "id": r.id,
            "app": r.app,
            "token_prefix": r.token_prefix,
            "created_at": r.created_at,
        }
        for r in Installation.query.filter_by(user_id=user_id)
        .order_by(Installation.app)
        .all()
    ]


def delete_installation(user_id, app):
    Installation.query.filter_by(user_id=user_id, app=app).delete(
        synchronize_session=False
    )
    _commit()
