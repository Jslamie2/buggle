"""Flask-SQLAlchemy models for Bugle's persisted domain."""
from dataclasses import asdict
from typing import Any

from sqlalchemy import CheckConstraint, Index, UniqueConstraint

from database import db


class User(db.Model):
    __tablename__ = "users"
    id = db.Column(db.String, primary_key=True)
    email = db.Column(db.String(254), nullable=False, unique=True, index=True)
    password_hash = db.Column(db.String, nullable=False)
    created_at = db.Column(db.Float, nullable=False)
    email_verified = db.Column(
        db.Boolean, nullable=False, default=True, server_default="1"
    )
    session_version = db.Column(
        db.Integer, nullable=False, default=0, server_default="0"
    )
    memberships = db.relationship(
        "Membership", back_populates="user", cascade="all, delete-orphan"
    )

    def __getitem__(self, key: str) -> Any:
        # Maintains the existing repository row-access contract for route code.
        return getattr(self, key)

    def public_dict(self):
        return {
            "id": self.id,
            "email": self.email,
            "email_verified": bool(self.email_verified),
        }


class FlyConnection(db.Model):
    __tablename__ = "fly_connections"
    user_id = db.Column(
        db.String, db.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    org = db.Column(db.String, nullable=False)
    encrypted_token = db.Column(db.LargeBinary, nullable=False)
    created_at = db.Column(db.Float, nullable=False)


class Installation(db.Model):
    __tablename__ = "installations"
    id = db.Column(db.String, primary_key=True)
    user_id = db.Column(
        db.String,
        db.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    app = db.Column(db.String, nullable=False)
    token_hash = db.Column(db.String, nullable=False, unique=True)
    token_prefix = db.Column(db.String, nullable=False)
    created_at = db.Column(db.Float, nullable=False)
    __table_args__ = (
        UniqueConstraint("user_id", "app", name="uq_installations_user_app"),
    )


class Hit(db.Model):
    __tablename__ = "hits"
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    user_id = db.Column(
        db.String,
        db.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    workspace_id = db.Column(
        db.String, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=True
    )
    org = db.Column(db.String, nullable=True)
    app = db.Column(db.String, nullable=False)
    machine = db.Column(db.String, nullable=False, default="")
    method = db.Column(db.String, nullable=False, default="")
    path = db.Column(db.String, nullable=False, default="")
    endpoint = db.Column(db.String, nullable=False, default="")
    request_id = db.Column(db.String, nullable=False, default="")
    user_fingerprint = db.Column(db.String(128), nullable=True)
    fingerprint_scope = db.Column(db.String(16), nullable=False, default="request")
    traffic_type = db.Column(db.String(16), nullable=False, default="")
    status = db.Column(db.Integer, nullable=False, default=0)
    duration_ms = db.Column(db.Integer, nullable=False, default=0)
    at = db.Column(db.Float, nullable=False, index=True)
    __table_args__ = (
        Index("hits_user_at", "user_id", "at"),
        Index("hits_user_app_at", "user_id", "app", "at"),
        Index("hits_workspace_app_at", "workspace_id", "app", "at"),
        Index("hits_workspace_org_app_request", "workspace_id", "org", "app", "request_id"),
    )


class App(db.Model):
    __tablename__ = "apps"
    id = db.Column(db.String, primary_key=True)
    workspace_id = db.Column(
        db.String, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    name = db.Column(db.String, nullable=False)
    repo_full_name = db.Column(db.String)
    default_branch = db.Column(db.String, nullable=False, default="main")
    last_synced_at = db.Column(db.Float, nullable=False)
    __table_args__ = (
        UniqueConstraint("workspace_id", "name", name="uq_apps_workspace_name"),
        Index("apps_workspace_name", "workspace_id", "name"),
    )


class Machine(db.Model):
    __tablename__ = "machines"
    id = db.Column(db.String, primary_key=True)
    workspace_id = db.Column(
        db.String, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    app_name = db.Column(db.String, nullable=False)
    machine_id = db.Column(db.String, nullable=False)
    name = db.Column(db.String)
    state = db.Column(db.String, nullable=False, default="unknown")
    region = db.Column(db.String)
    updated_at = db.Column(db.Float, nullable=False)
    __table_args__ = (
        UniqueConstraint("workspace_id", "app_name", "machine_id", name="uq_machine_app_id"),
        Index("machines_workspace_app", "workspace_id", "app_name"),
    )


class LogEntry(db.Model):
    __tablename__ = "logs"
    id = db.Column(db.String, primary_key=True)
    workspace_id = db.Column(
        db.String, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    app_name = db.Column(db.String, nullable=False)
    org = db.Column(db.String)
    instance = db.Column(db.String)
    timestamp = db.Column(db.Float, nullable=False, index=True)
    level = db.Column(db.String, nullable=False, default="info")
    message = db.Column(db.Text, nullable=False)
    fingerprint = db.Column(db.String, nullable=False)
    raw_json = db.Column(db.JSON)
    __table_args__ = (
        UniqueConstraint("workspace_id", "app_name", "fingerprint", name="uq_log_dedupe"),
        Index("logs_workspace_app_time", "workspace_id", "app_name", "timestamp"),
    )


class Summary(db.Model):
    __tablename__ = "summaries"
    id = db.Column(db.String, primary_key=True)
    workspace_id = db.Column(
        db.String, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    app_name = db.Column(db.String, nullable=False)
    org = db.Column(db.String)
    health = db.Column(db.String, nullable=False, default="unknown")
    title = db.Column(db.String(160), nullable=False, default="Issue summary")
    diagnosis = db.Column(db.JSON)
    what_happened = db.Column(db.Text, nullable=False)
    fix = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.Float, nullable=False, index=True)
    __table_args__ = (Index("summaries_workspace_app_time", "workspace_id", "app_name", "created_at"),)


class BloggerDraft(db.Model):
    __tablename__ = "blogger_drafts"
    id = db.Column(db.String, primary_key=True)
    workspace_id = db.Column(
        db.String, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    org = db.Column(db.String, nullable=False)
    app_name = db.Column(db.String, nullable=False)
    result = db.Column(db.JSON, nullable=False)
    created_at = db.Column(db.Float, nullable=False, index=True)
    __table_args__ = (
        Index(
            "blogger_drafts_workspace_org_app_time",
            "workspace_id",
            "org",
            "app_name",
            "created_at",
        ),
    )


class ChatMessage(db.Model):
    __tablename__ = "chat_messages"
    id = db.Column(db.String, primary_key=True)
    workspace_id = db.Column(
        db.String, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    app_name = db.Column(db.String, nullable=False)
    role = db.Column(db.String, nullable=False)
    content = db.Column(db.Text, nullable=False)
    question_hash = db.Column(db.String)
    job_id = db.Column(db.String)
    created_at = db.Column(db.Float, nullable=False, index=True)
    __table_args__ = (Index("chat_workspace_app_time", "workspace_id", "app_name", "created_at"),)


class FixProposal(db.Model):
    __tablename__ = "fix_proposals"
    id = db.Column(db.String, primary_key=True)
    workspace_id = db.Column(
        db.String, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    app_name = db.Column(db.String, nullable=False)
    repo_full_name = db.Column(db.String, nullable=False)
    pull_number = db.Column(db.Integer, nullable=False)
    pull_url = db.Column(db.String, nullable=False)
    title = db.Column(db.String, nullable=False)
    description = db.Column(db.Text, nullable=False)
    head_branch = db.Column(db.String, nullable=False)
    base_branch = db.Column(db.String, nullable=False)
    labels = db.Column(db.JSON, nullable=False, default=list)
    state = db.Column(db.String, nullable=False, default="open")
    created_at = db.Column(db.Float, nullable=False)
    reviewed_at = db.Column(db.Float)
    __table_args__ = (
        UniqueConstraint("repo_full_name", "pull_number", name="uq_fix_pr"),
        Index("fix_workspace_state", "workspace_id", "state"),
    )


class UserSession(db.Model):
    __tablename__ = "sessions"
    id = db.Column(db.String, primary_key=True)
    user_id = db.Column(
        db.String, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    created_at = db.Column(db.Float, nullable=False)
    expires_at = db.Column(db.Float, nullable=False, index=True)
    revoked_at = db.Column(db.Float)


class AdvisorNote(db.Model):
    __tablename__ = "advisor_notes"
    id = db.Column(db.String, primary_key=True)
    workspace_id = db.Column(
        db.String, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    recommendation = db.Column(db.Text, nullable=False)
    metrics = db.Column(db.JSON, nullable=False)
    created_at = db.Column(db.Float, nullable=False, index=True)


class Post(db.Model):
    __tablename__ = "posts"
    id = db.Column(db.String, primary_key=True)
    title = db.Column(db.String, nullable=False)
    body = db.Column(db.Text, nullable=False)
    source = db.Column(db.String, nullable=False, default="agent")
    created_at = db.Column(db.Float, nullable=False, index=True)


class AuthAttempt(db.Model):
    __tablename__ = "auth_attempts"
    id = db.Column(db.Integer, primary_key=True)
    ip_hash = db.Column(db.String, nullable=False, index=True)
    action = db.Column(db.String, nullable=False)
    at = db.Column(db.Float, nullable=False, index=True)
    __table_args__ = (Index("auth_attempts_ip_action_at", "ip_hash", "action", "at"),)


class AuthLoginFailure(db.Model):
    __tablename__ = "auth_login_failures"
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(254), nullable=False, index=True)
    at = db.Column(db.Float, nullable=False, index=True)
    __table_args__ = (Index("auth_login_failures_email_at", "email", "at"),)


class AuthToken(db.Model):
    __tablename__ = "auth_tokens"
    id = db.Column(db.String, primary_key=True)
    user_id = db.Column(
        db.String,
        db.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    kind = db.Column(db.String, nullable=False)
    token_hash = db.Column(db.String, nullable=False, unique=True)
    expires_at = db.Column(db.Float, nullable=False)
    created_at = db.Column(db.Float, nullable=False)
    __table_args__ = (Index("auth_tokens_user_kind", "user_id", "kind"),)


class Workspace(db.Model):
    __tablename__ = "workspaces"
    id = db.Column(db.String, primary_key=True)
    name = db.Column(db.String(80), nullable=False)
    owner_id = db.Column(
        db.String,
        db.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_at = db.Column(db.Float, nullable=False)
    memberships = db.relationship(
        "Membership", back_populates="workspace", cascade="all, delete-orphan"
    )

    def to_dict(self):
        return {"id": self.id, "name": self.name, "owner_id": self.owner_id}


class Membership(db.Model):
    __tablename__ = "memberships"
    workspace_id = db.Column(
        db.String, db.ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    user_id = db.Column(
        db.String, db.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    role = db.Column(db.String, nullable=False)
    joined_at = db.Column(db.Float, nullable=False)
    __table_args__ = (
        CheckConstraint(
            "role IN ('owner','admin','member')", name="ck_membership_role"
        ),
    )
    workspace = db.relationship("Workspace", back_populates="memberships")
    user = db.relationship("User", back_populates="memberships")


class WorkspaceInvite(db.Model):
    __tablename__ = "workspace_invites"
    id = db.Column(db.String, primary_key=True)
    workspace_id = db.Column(
        db.String, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    email = db.Column(db.String(254), nullable=False)
    role = db.Column(db.String, nullable=False)
    token_hash = db.Column(db.String, nullable=False, unique=True)
    invited_by = db.Column(
        db.String, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    expires_at = db.Column(db.Float, nullable=False)
    accepted_at = db.Column(db.Float)
    created_at = db.Column(db.Float, nullable=False)
    __table_args__ = (
        CheckConstraint("role IN ('admin','member')", name="ck_invite_role"),
        Index("workspace_invites_email", "email", "expires_at"),
    )


class WorkspaceFlyConnection(db.Model):
    __tablename__ = "workspace_fly_connections"
    workspace_id = db.Column(
        db.String, db.ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    org = db.Column(db.String, nullable=False)
    encrypted_token = db.Column(db.LargeBinary, nullable=False)
    created_at = db.Column(db.Float, nullable=False)


class WorkspaceFlyOrganization(db.Model):
    """An encrypted, org-scoped Fly token saved to a workspace."""
    __tablename__ = "workspace_fly_organizations"
    workspace_id = db.Column(
        db.String, db.ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    org = db.Column(db.String, primary_key=True)
    encrypted_token = db.Column(db.LargeBinary, nullable=False)
    created_at = db.Column(db.Float, nullable=False)


class WorkspaceActiveFlyOrganization(db.Model):
    __tablename__ = "workspace_active_fly_organizations"
    workspace_id = db.Column(
        db.String, db.ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    org = db.Column(db.String, nullable=False)


class WorkspaceInstallation(db.Model):
    __tablename__ = "workspace_installations"
    id = db.Column(db.String, primary_key=True)
    workspace_id = db.Column(
        db.String,
        db.ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    app = db.Column(db.String, nullable=False)
    token_hash = db.Column(db.String, nullable=False, unique=True)
    token_prefix = db.Column(db.String, nullable=False)
    created_at = db.Column(db.Float, nullable=False)
    __table_args__ = (
        UniqueConstraint("workspace_id", "app", name="uq_workspace_installations_app"),
    )


class WorkspaceHit(db.Model):
    __tablename__ = "workspace_hits"
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    workspace_id = db.Column(
        db.String,
        db.ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    org = db.Column(db.String, nullable=True)
    app = db.Column(db.String, nullable=False)
    machine = db.Column(db.String, nullable=False, default="")
    method = db.Column(db.String, nullable=False, default="")
    path = db.Column(db.String, nullable=False, default="")
    endpoint = db.Column(db.String, nullable=False, default="")
    request_id = db.Column(db.String, nullable=False, default="")
    user_fingerprint = db.Column(db.String(128), nullable=True)
    fingerprint_scope = db.Column(db.String(16), nullable=False, default="request")
    traffic_type = db.Column(db.String(16), nullable=False, default="")
    status = db.Column(db.Integer, nullable=False, default=0)
    duration_ms = db.Column(db.Integer, nullable=False, default=0)
    at = db.Column(db.Float, nullable=False, index=True)
    __table_args__ = (
        Index("workspace_hits_at", "workspace_id", "at"),
        Index("workspace_hits_app_at", "workspace_id", "app", "at"),
        Index("workspace_hits_org_app_request", "workspace_id", "org", "app", "request_id"),
    )


class TelegramConnection(db.Model):
    __tablename__ = "telegram_connections"
    workspace_id = db.Column(
        db.String, db.ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    encrypted_token = db.Column(db.LargeBinary, nullable=False)
    chat_id = db.Column(db.String, nullable=False)
    bot_username = db.Column(db.String, nullable=False, default="")
    connected_at = db.Column(db.Float, nullable=False)


class SentNotification(db.Model):
    __tablename__ = "sent_notifications"
    id = db.Column(db.Integer, primary_key=True)
    workspace_id = db.Column(
        db.String,
        db.ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    fingerprint = db.Column(db.String, nullable=False)
    kind = db.Column(db.String, nullable=False)
    message_id = db.Column(db.String)
    sent_at = db.Column(db.Float, nullable=False)
    __table_args__ = (
        UniqueConstraint(
            "workspace_id", "fingerprint", name="uq_sent_notification_fingerprint"
        ),
    )


class BlogPost(db.Model):
    __tablename__ = "blog_posts"
    slug = db.Column(db.String, primary_key=True)
    title = db.Column(db.String, nullable=False)
    tag = db.Column(db.String, nullable=False)
    date = db.Column(db.String, nullable=False)
    read_minutes = db.Column(db.Integer, nullable=False)
    excerpt = db.Column(db.String, nullable=False)
    body_json = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.Float, nullable=False)
