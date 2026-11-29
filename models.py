"""Persistence models for Fly organization monitoring and SDK telemetry."""
from sqlalchemy import Index, UniqueConstraint

from database import db


class SystemPrincipal(db.Model):
    """Non-login owner row retained for legacy workspace foreign keys."""
    __tablename__ = "users"
    id = db.Column(db.String, primary_key=True)
    email = db.Column(db.String(254), nullable=False, unique=True, index=True)
    password_hash = db.Column(db.String, nullable=False)
    created_at = db.Column(db.Float, nullable=False)
    email_verified = db.Column(db.Boolean, nullable=False, default=True, server_default="1")
    session_version = db.Column(db.Integer, nullable=False, default=0, server_default="0")


class Workspace(db.Model):
    """Storage partition retained for existing org-scoped telemetry history."""
    __tablename__ = "workspaces"
    id = db.Column(db.String, primary_key=True)
    name = db.Column(db.String(80), nullable=False)
    owner_id = db.Column(db.String, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    created_at = db.Column(db.Float, nullable=False)


class WorkspaceActiveFlyOrganization(db.Model):
    __tablename__ = "workspace_active_fly_organizations"
    workspace_id = db.Column(
        db.String, db.ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    org = db.Column(db.String, nullable=False)


class WorkspaceFlyOrganization(db.Model):
    """Saved organization mapping with its Fly token encrypted at rest."""
    __tablename__ = "workspace_fly_organizations"
    workspace_id = db.Column(
        db.String, db.ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    org = db.Column(db.String, primary_key=True)
    created_at = db.Column(db.Float, nullable=False)
    encrypted_token = db.Column(db.Text)


class TelegramConnection(db.Model):
    """Telegram chat linked to one organization workspace."""
    __tablename__ = "telegram_connections"
    workspace_id = db.Column(
        db.String, db.ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    org = db.Column(db.String, primary_key=True)
    chat_id = db.Column(db.String, nullable=False)
    username = db.Column(db.String(128))
    linked_at = db.Column(db.Float, nullable=False)


class Diagnosis(db.Model):
    """Structured diagnosis records submitted by the Sprite agents."""
    __tablename__ = "diagnoses"
    id = db.Column(db.String, primary_key=True)
    workspace_id = db.Column(
        db.String, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    org = db.Column(db.String, nullable=False)
    app_name = db.Column(db.String, nullable=False)
    health = db.Column(db.String, nullable=False, default="unknown")
    title = db.Column(db.String(160), nullable=False)
    payload = db.Column(db.JSON, nullable=False)
    created_at = db.Column(db.Float, nullable=False, index=True)
    __table_args__ = (
        Index("diagnoses_workspace_org_app_time", "workspace_id", "org", "app_name", "created_at"),
    )


class Incident(db.Model):
    """Latest state for a diagnosis fingerprint within an org and app."""
    __tablename__ = "incidents"
    id = db.Column(db.String, primary_key=True)
    workspace_id = db.Column(
        db.String, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    org = db.Column(db.String, nullable=False)
    app_name = db.Column(db.String, nullable=False)
    fingerprint = db.Column(db.String(128), nullable=False)
    title = db.Column(db.String(200), nullable=False)
    severity = db.Column(db.String(32), nullable=False, default="unknown")
    occurrences = db.Column(db.Integer, nullable=False, default=1)
    last_seen_at = db.Column(db.Float, nullable=False)
    payload = db.Column(db.JSON, nullable=False)
    __table_args__ = (
        UniqueConstraint("workspace_id", "org", "app_name", "fingerprint", name="uq_incident_scope_fingerprint"),
        Index("incidents_workspace_org_app_seen", "workspace_id", "org", "app_name", "last_seen_at"),
    )


class Hit(db.Model):
    __tablename__ = "hits"
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    user_id = db.Column(db.String, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True)
    workspace_id = db.Column(db.String, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=True)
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
        Index("hits_workspace_app_at", "workspace_id", "app", "at"),
        Index("hits_workspace_org_app_request", "workspace_id", "org", "app", "request_id"),
    )


class WorkspaceHit(db.Model):
    __tablename__ = "workspace_hits"
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    workspace_id = db.Column(
        db.String, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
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
        Index("workspace_hits_app_at", "workspace_id", "app", "at"),
        Index("workspace_hits_org_app_request", "workspace_id", "org", "app", "request_id"),
    )


class App(db.Model):
    __tablename__ = "apps"
    id = db.Column(db.String, primary_key=True)
    workspace_id = db.Column(db.String, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False)
    org = db.Column(db.String, nullable=False, default="")
    name = db.Column(db.String, nullable=False)
    last_synced_at = db.Column(db.Float, nullable=False)
    __table_args__ = (
        UniqueConstraint("workspace_id", "org", "name", name="uq_apps_workspace_org_name"),
        Index("apps_workspace_org_name", "workspace_id", "org", "name"),
    )


class Machine(db.Model):
    __tablename__ = "machines"
    id = db.Column(db.String, primary_key=True)
    workspace_id = db.Column(db.String, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False)
    org = db.Column(db.String, nullable=False, default="")
    app_name = db.Column(db.String, nullable=False)
    machine_id = db.Column(db.String, nullable=False)
    name = db.Column(db.String)
    state = db.Column(db.String, nullable=False, default="unknown")
    region = db.Column(db.String)
    updated_at = db.Column(db.Float, nullable=False)
    __table_args__ = (
        UniqueConstraint("workspace_id", "org", "app_name", "machine_id", name="uq_machine_org_app_id"),
        Index("machines_workspace_org_app", "workspace_id", "org", "app_name"),
    )


class LogEntry(db.Model):
    __tablename__ = "logs"
    id = db.Column(db.String, primary_key=True)
    workspace_id = db.Column(db.String, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False)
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
        Index("logs_workspace_org_app_time", "workspace_id", "org", "app_name", "timestamp"),
    )


class Summary(db.Model):
    __tablename__ = "summaries"
    id = db.Column(db.String, primary_key=True)
    workspace_id = db.Column(db.String, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False)
    app_name = db.Column(db.String, nullable=False)
    org = db.Column(db.String)
    health = db.Column(db.String, nullable=False, default="unknown")
    title = db.Column(db.String(160), nullable=False, default="Issue summary")
    diagnosis = db.Column(db.JSON)
    what_happened = db.Column(db.Text, nullable=False)
    fix = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.Float, nullable=False, index=True)
    __table_args__ = (
        Index("summaries_workspace_org_app_time", "workspace_id", "org", "app_name", "created_at"),
    )
