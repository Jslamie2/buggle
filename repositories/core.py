"""ORM schema initialization and legacy data migration."""
import time
import uuid
from sqlalchemy import inspect, text
from database import db
from models import (
    AuthAttempt,
    AuthLoginFailure,
    AuthToken,
    BlogPost,
    FlyConnection,
    Hit,
    Installation,
    Membership,
    SentNotification,
    TelegramConnection,
    User,
    Workspace,
    WorkspaceFlyConnection,
    WorkspaceHit,
    WorkspaceInstallation,
    WorkspaceInvite,
)
from .base import _commit


def init_db():
    """Create mapped tables, add old account columns, and copy legacy user data."""
    db.create_all()
    inspector = inspect(db.engine)
    user_columns = {item["name"] for item in inspector.get_columns("users")}
    hit_columns = {item["name"] for item in inspector.get_columns("hits")}
    workspace_hit_columns = {
        item["name"] for item in inspector.get_columns("workspace_hits")
    }
    log_columns = {item["name"] for item in inspector.get_columns("logs")}
    summary_columns = {item["name"] for item in inspector.get_columns("summaries")}
    with db.engine.begin() as connection:
        if "email_verified" not in user_columns:
            connection.execute(
                text(
                    "ALTER TABLE users ADD COLUMN email_verified BOOLEAN NOT NULL DEFAULT 1"
                )
            )
        if "session_version" not in user_columns:
            connection.execute(
                text(
                    "ALTER TABLE users ADD COLUMN session_version INTEGER NOT NULL DEFAULT 0"
                )
            )
        if "workspace_id" not in hit_columns:
            connection.execute(text("ALTER TABLE hits ADD COLUMN workspace_id VARCHAR"))
        if "org" not in hit_columns:
            connection.execute(text("ALTER TABLE hits ADD COLUMN org VARCHAR"))
        if "endpoint" not in hit_columns:
            connection.execute(
                text("ALTER TABLE hits ADD COLUMN endpoint VARCHAR(512) NOT NULL DEFAULT ''")
            )
        if "request_id" not in hit_columns:
            connection.execute(
                text("ALTER TABLE hits ADD COLUMN request_id VARCHAR(64) NOT NULL DEFAULT ''")
            )
        if "user_fingerprint" not in hit_columns:
            connection.execute(
                text("ALTER TABLE hits ADD COLUMN user_fingerprint VARCHAR(128)")
            )
        if "fingerprint_scope" not in hit_columns:
            connection.execute(
                text("ALTER TABLE hits ADD COLUMN fingerprint_scope VARCHAR(16) NOT NULL DEFAULT 'request'")
            )
        if "traffic_type" not in hit_columns:
            connection.execute(
                text("ALTER TABLE hits ADD COLUMN traffic_type VARCHAR(16) NOT NULL DEFAULT ''")
            )
        if "org" not in workspace_hit_columns:
            connection.execute(
                text("ALTER TABLE workspace_hits ADD COLUMN org VARCHAR")
            )
        if "endpoint" not in workspace_hit_columns:
            connection.execute(
                text("ALTER TABLE workspace_hits ADD COLUMN endpoint VARCHAR(512) NOT NULL DEFAULT ''")
            )
        if "request_id" not in workspace_hit_columns:
            connection.execute(
                text("ALTER TABLE workspace_hits ADD COLUMN request_id VARCHAR(64) NOT NULL DEFAULT ''")
            )
        if "user_fingerprint" not in workspace_hit_columns:
            connection.execute(
                text("ALTER TABLE workspace_hits ADD COLUMN user_fingerprint VARCHAR(128)")
            )
        if "fingerprint_scope" not in workspace_hit_columns:
            connection.execute(
                text("ALTER TABLE workspace_hits ADD COLUMN fingerprint_scope VARCHAR(16) NOT NULL DEFAULT 'request'")
            )
        if "traffic_type" not in workspace_hit_columns:
            connection.execute(
                text("ALTER TABLE workspace_hits ADD COLUMN traffic_type VARCHAR(16) NOT NULL DEFAULT ''")
            )
        if "org" not in log_columns:
            connection.execute(text("ALTER TABLE logs ADD COLUMN org VARCHAR"))
        if "org" not in summary_columns:
            connection.execute(text("ALTER TABLE summaries ADD COLUMN org VARCHAR"))
        if "health" not in summary_columns:
            connection.execute(
                text("ALTER TABLE summaries ADD COLUMN health VARCHAR NOT NULL DEFAULT 'unknown'")
            )
        if "title" not in summary_columns:
            connection.execute(
                text("ALTER TABLE summaries ADD COLUMN title VARCHAR(160) NOT NULL DEFAULT 'Issue summary'")
            )
        if "diagnosis" not in summary_columns:
            connection.execute(text("ALTER TABLE summaries ADD COLUMN diagnosis JSON"))
        # Older SQLite schemas retain their original NOT NULL user_id and use
        # workspace_hits for workspace events. PostgreSQL can safely loosen it
        # so the shared global ingestion key does not require an account row.
        if db.engine.dialect.name == "postgresql":
            connection.execute(text("ALTER TABLE hits ALTER COLUMN user_id DROP NOT NULL"))
    # Create indexes after additive column migrations because old hit tables
    # may not have the newly introduced endpoint/request identity columns yet.
    for table in db.metadata.sorted_tables:
        for index in table.indexes:
            index.create(bind=db.engine, checkfirst=True)
    for user in User.query.all():
        _ensure_personal_workspace(user.id, user.email)
    _migrate_legacy_user_data()


def _ensure_personal_workspace(user_id, email):
    if Membership.query.filter_by(user_id=user_id).first():
        return
    workspace_id = str(uuid.uuid4())
    display = email.split("@", 1)[0][:80] or "Personal"
    db.session.add(
        Workspace(
            id=workspace_id,
            name=f"{display}'s workspace",
            owner_id=user_id,
            created_at=time.time(),
        )
    )
    db.session.add(
        Membership(
            workspace_id=workspace_id,
            user_id=user_id,
            role="owner",
            joined_at=time.time(),
        )
    )
    _commit()


def _migrate_legacy_user_data():
    """Move rows from the prior single-user tables into each owner's workspace."""
    for user in User.query.all():
        membership = Membership.query.filter_by(user_id=user.id, role="owner").first()
        if not membership:
            continue
        wid = membership.workspace_id
        old_fly = db.session.get(FlyConnection, user.id)
        if old_fly and not db.session.get(WorkspaceFlyConnection, wid):
            db.session.add(
                WorkspaceFlyConnection(
                    workspace_id=wid,
                    org=old_fly.org,
                    encrypted_token=old_fly.encrypted_token,
                    created_at=old_fly.created_at,
                )
            )
        for old in Installation.query.filter_by(user_id=user.id).all():
            if not WorkspaceInstallation.query.filter_by(
                workspace_id=wid, app=old.app
            ).first():
                db.session.add(
                    WorkspaceInstallation(
                        id=old.id,
                        workspace_id=wid,
                        app=old.app,
                        token_hash=old.token_hash,
                        token_prefix=old.token_prefix,
                        created_at=old.created_at,
                    )
                )
        for old in Hit.query.filter_by(user_id=user.id).all():
            if not WorkspaceHit.query.filter_by(
                workspace_id=wid,
                app=old.app,
                at=old.at,
                method=old.method,
                path=old.path,
            ).first():
                db.session.add(
                    WorkspaceHit(
                        workspace_id=wid,
                        org=old.org,
                        app=old.app,
                        machine=old.machine,
                        method=old.method,
                        path=old.path,
                        endpoint=old.endpoint,
                        request_id=old.request_id,
                        user_fingerprint=old.user_fingerprint,
                        fingerprint_scope=old.fingerprint_scope,
                        traffic_type=old.traffic_type,
                        status=old.status,
                        duration_ms=old.duration_ms,
                        at=old.at,
                    )
                )
    _commit()
