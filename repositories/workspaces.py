"""Workspace, membership, and invitation persistence operations."""
import hashlib
import time
import uuid
from database import db
from models import Membership, User, Workspace, WorkspaceInvite
from .base import _commit


def list_workspaces(user_id):
    rows = (
        db.session.query(
            Workspace.id, Workspace.name, Workspace.owner_id, Membership.role
        )
        .join(Membership, Membership.workspace_id == Workspace.id)
        .filter(Membership.user_id == user_id)
        .order_by(Workspace.created_at)
        .all()
    )
    return [dict(row._mapping) for row in rows]


def list_pending_invites(email):
    rows = (
        db.session.query(
            WorkspaceInvite.id,
            WorkspaceInvite.workspace_id,
            WorkspaceInvite.email,
            WorkspaceInvite.role,
            WorkspaceInvite.expires_at,
            Workspace.name.label("workspace_name"),
        )
        .join(Workspace, Workspace.id == WorkspaceInvite.workspace_id)
        .filter(
            WorkspaceInvite.email == email,
            WorkspaceInvite.accepted_at.is_(None),
            WorkspaceInvite.expires_at > time.time(),
        )
        .order_by(WorkspaceInvite.created_at.desc())
        .all()
    )
    return [dict(row._mapping) for row in rows]


def get_workspace(workspace_id):
    workspace = db.session.get(Workspace, workspace_id)
    return workspace.to_dict() if workspace else None


def workspace_role(workspace_id, user_id):
    membership = db.session.get(Membership, (workspace_id, user_id))
    return membership.role if membership else None


def create_workspace(user_id, name):
    workspace = Workspace(
        id=str(uuid.uuid4()), name=name, owner_id=user_id, created_at=time.time()
    )
    db.session.add(workspace)
    db.session.add(
        Membership(
            workspace_id=workspace.id,
            user_id=user_id,
            role="owner",
            joined_at=time.time(),
        )
    )
    _commit()
    return workspace.to_dict()


def list_workspace_members(workspace_id):
    rows = (
        db.session.query(User.id, User.email, Membership.role, Membership.joined_at)
        .join(Membership, Membership.user_id == User.id)
        .filter(Membership.workspace_id == workspace_id)
        .order_by(Membership.joined_at)
        .all()
    )
    return [dict(row._mapping) for row in rows]


def create_workspace_invite(
    workspace_id, email, role, inviter_id, raw_token, expires_at
):
    WorkspaceInvite.query.filter_by(
        workspace_id=workspace_id, email=email, accepted_at=None
    ).delete(synchronize_session=False)
    db.session.add(
        WorkspaceInvite(
            id=str(uuid.uuid4()),
            workspace_id=workspace_id,
            email=email,
            role=role,
            token_hash=hashlib.sha256(raw_token.encode()).hexdigest(),
            invited_by=inviter_id,
            expires_at=expires_at,
            created_at=time.time(),
        )
    )
    _commit()


def get_workspace_invite(raw_token):
    inv = (
        WorkspaceInvite.query.filter_by(
            token_hash=hashlib.sha256(raw_token.encode()).hexdigest(), accepted_at=None
        )
        .filter(WorkspaceInvite.expires_at > time.time())
        .first()
    )
    if not inv:
        return None
    workspace = db.session.get(Workspace, inv.workspace_id)
    return {
        "id": inv.id,
        "workspace_id": inv.workspace_id,
        "email": inv.email,
        "role": inv.role,
        "workspace_name": workspace.name,
    }


def accept_workspace_invite(raw_token, user_id, email):
    inv = (
        WorkspaceInvite.query.filter_by(
            token_hash=hashlib.sha256(raw_token.encode()).hexdigest(), accepted_at=None
        )
        .filter(WorkspaceInvite.expires_at > time.time())
        .first()
    )
    if not inv or inv.email != email:
        return None
    wid = inv.workspace_id
    if not db.session.get(Membership, (wid, user_id)):
        db.session.add(
            Membership(
                workspace_id=wid, user_id=user_id, role=inv.role, joined_at=time.time()
            )
        )
    inv.accepted_at = time.time()
    _commit()
    return wid


def delete_workspace_member(workspace_id, user_id):
    Membership.query.filter_by(workspace_id=workspace_id, user_id=user_id).filter(
        Membership.role != "owner"
    ).delete(synchronize_session=False)
    _commit()
