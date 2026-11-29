"""Schema setup and migration to the reduced Fly monitoring data model."""
import hashlib
import time

from sqlalchemy import inspect, text

from database import db
from models import (
    App,
    Hit,
    Machine,
    SystemPrincipal,
    Workspace,
    WorkspaceActiveFlyOrganization,
    WorkspaceFlyOrganization,
    WorkspaceHit,
)

SYSTEM_OWNER_ID = "bugle-fly-token-principal"
SYSTEM_OWNER_EMAIL = "fly-token-principal@bugle.invalid"
_REMOVED_TABLES = (
    "auth_tokens", "auth_attempts", "auth_login_failures", "sessions",
    "memberships", "workspace_invites", "fly_connections",
    "workspace_fly_connections", "installations", "workspace_installations",
    "blogger_drafts", "chat_messages", "fix_proposals", "advisor_notes",
    "posts", "blog_posts", "telegram_connections", "sent_notifications",
)


def _add_column(connection, columns, table, name, definition):
    if name not in columns:
        connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {definition}"))


def init_db():
    """Initialize only active-flow tables and remove retired feature storage."""
    db.create_all()
    inspector = inspect(db.engine)
    with db.engine.begin() as connection:
        hit_columns = {item["name"] for item in inspector.get_columns("hits")}
        workspace_hit_columns = {
            item["name"] for item in inspector.get_columns("workspace_hits")
        }
        _add_column(connection, hit_columns, "hits", "workspace_id", "VARCHAR")
        _add_column(connection, hit_columns, "hits", "org", "VARCHAR")
        for column, definition in (
            ("endpoint", "VARCHAR(512) NOT NULL DEFAULT ''"),
            ("request_id", "VARCHAR(64) NOT NULL DEFAULT ''"),
            ("user_fingerprint", "VARCHAR(128)"),
            ("fingerprint_scope", "VARCHAR(16) NOT NULL DEFAULT 'request'"),
            ("traffic_type", "VARCHAR(16) NOT NULL DEFAULT ''"),
        ):
            _add_column(connection, hit_columns, "hits", column, definition)
        _add_column(connection, workspace_hit_columns, "workspace_hits", "org", "VARCHAR")
        for column, definition in (
            ("endpoint", "VARCHAR(512) NOT NULL DEFAULT ''"),
            ("request_id", "VARCHAR(64) NOT NULL DEFAULT ''"),
            ("user_fingerprint", "VARCHAR(128)"),
            ("fingerprint_scope", "VARCHAR(16) NOT NULL DEFAULT 'request'"),
            ("traffic_type", "VARCHAR(16) NOT NULL DEFAULT ''"),
        ):
            _add_column(connection, workspace_hit_columns, "workspace_hits", column, definition)
        log_columns = {item["name"] for item in inspector.get_columns("logs")}
        summary_columns = {item["name"] for item in inspector.get_columns("summaries")}
        _add_column(connection, log_columns, "logs", "org", "VARCHAR")
        _add_column(connection, summary_columns, "summaries", "org", "VARCHAR")
        _add_column(connection, summary_columns, "summaries", "health", "VARCHAR NOT NULL DEFAULT 'unknown'")
        _add_column(connection, summary_columns, "summaries", "title", "VARCHAR(160) NOT NULL DEFAULT 'Issue summary'")
        _add_column(connection, summary_columns, "summaries", "diagnosis", "JSON")

        # Erase legacy credentials and remove the no-longer-used token column,
        # retaining the organization mapping that scopes existing telemetry.
        tables = set(inspect(db.engine).get_table_names())
        if "workspace_fly_organizations" in tables:
            columns = {item["name"] for item in inspect(db.engine).get_columns("workspace_fly_organizations")}
            if "encrypted_token" in columns:
                connection.execute(text("UPDATE workspace_fly_organizations SET encrypted_token = ''"))
                connection.execute(text("ALTER TABLE workspace_fly_organizations DROP COLUMN encrypted_token"))

        if db.engine.dialect.name == "postgresql":
            connection.execute(text("ALTER TABLE hits ALTER COLUMN user_id DROP NOT NULL"))

    _migrate_org_scoped_snapshots()

    # Move legacy user-level hits into their workspace before retiring account
    # memberships. Existing workspace hits and summary history stay in place.
    _migrate_legacy_hits()
    _ensure_system_owner()

    # Reassign retained workspace partitions to the single non-login system row.
    db.session.query(Workspace).update(
        {Workspace.owner_id: SYSTEM_OWNER_ID}, synchronize_session=False
    )
    db.session.query(Hit).update(
        {Hit.user_id: SYSTEM_OWNER_ID}, synchronize_session=False
    )
    db.session.commit()

    # Drop feature tables in dependency-safe order. They are no longer mapped,
    # initialized, queried, or written by this service.
    with db.engine.begin() as connection:
        existing = set(inspect(db.engine).get_table_names())
        for table in _REMOVED_TABLES:
            if table in existing:
                connection.execute(text(f'DROP TABLE "{table}"'))

    db.session.query(SystemPrincipal).filter(
        SystemPrincipal.id != SYSTEM_OWNER_ID
    ).delete(synchronize_session=False)
    db.session.commit()

    for table in db.metadata.sorted_tables:
        for index in table.indexes:
            index.create(bind=db.engine, checkfirst=True)


def _migrate_org_scoped_snapshots():
    """Scope app and machine snapshots by org, including same-name apps."""
    inspector = inspect(db.engine)
    dialect = db.engine.dialect.name
    for table_name, model, old_constraint, new_constraint, columns in (
        (
            "apps", App, "uq_apps_workspace_name", "uq_apps_workspace_org_name",
            ("id", "workspace_id", "name", "last_synced_at"),
        ),
        (
            "machines", Machine, "uq_machine_app_id", "uq_machine_org_app_id",
            ("id", "workspace_id", "app_name", "machine_id", "name", "state", "region", "updated_at"),
        ),
    ):
        names = {column["name"] for column in inspector.get_columns(table_name)}
        if "org" not in names:
            if dialect == "sqlite":
                legacy = f"{table_name}_pre_org"
                with db.engine.begin() as connection:
                    connection.execute(text(f"ALTER TABLE {table_name} RENAME TO {legacy}"))
                    model.__table__.create(bind=connection, checkfirst=False)
                    target_columns = ", ".join(
                        ("workspace_id, org, " + ", ".join(
                            name for name in columns if name != "workspace_id"
                        ))
                    )
                    select_values = (
                        "legacy.workspace_id, COALESCE(mapping.org, ''), "
                        + ", ".join(
                            f"legacy.{name}" for name in columns
                            if name != "workspace_id"
                        )
                    )
                    connection.execute(text(
                        f"INSERT INTO {table_name} ({target_columns}) "
                        f"SELECT {select_values} FROM {legacy} AS legacy "
                        "LEFT JOIN workspace_active_fly_organizations AS mapping "
                        "ON mapping.workspace_id = legacy.workspace_id"
                    ))
                    connection.execute(text(f"DROP TABLE {legacy}"))
            else:
                with db.engine.begin() as connection:
                    connection.execute(text(
                        f"ALTER TABLE {table_name} ADD COLUMN org VARCHAR NOT NULL DEFAULT ''"
                    ))
                    connection.execute(text(
                        f"UPDATE {table_name} AS target SET org = COALESCE(("
                        "SELECT org FROM workspace_active_fly_organizations mapping "
                        "WHERE mapping.workspace_id = target.workspace_id LIMIT 1), '')"
                    ))

        if dialect == "postgresql":
            unique_names = {
                item.get("name")
                for item in inspect(db.engine).get_unique_constraints(table_name)
            }
            if old_constraint in unique_names:
                with db.engine.begin() as connection:
                    connection.execute(text(
                        f"ALTER TABLE {table_name} DROP CONSTRAINT {old_constraint}"
                    ))
            if new_constraint not in unique_names:
                with db.engine.begin() as connection:
                    if table_name == "apps":
                        connection.execute(text(
                            "ALTER TABLE apps ADD CONSTRAINT uq_apps_workspace_org_name "
                            "UNIQUE (workspace_id, org, name)"
                        ))
                    else:
                        connection.execute(text(
                            "ALTER TABLE machines ADD CONSTRAINT uq_machine_org_app_id "
                            "UNIQUE (workspace_id, org, app_name, machine_id)"
                        ))
    with db.engine.begin() as connection:
        for index in (
            "apps_workspace_name",
            "machines_workspace_app",
            "logs_workspace_app_time",
            "summaries_workspace_app_time",
            "hits_user_at",
            "hits_user_app_at",
        ):
            connection.execute(text(f'DROP INDEX IF EXISTS "{index}"'))


def _ensure_system_owner():
    principal = db.session.get(SystemPrincipal, SYSTEM_OWNER_ID)
    if principal is None:
        principal = SystemPrincipal(
            id=SYSTEM_OWNER_ID,
            email=SYSTEM_OWNER_EMAIL,
            password_hash="!disabled-system-principal!",
            created_at=time.time(),
            email_verified=True,
            session_version=0,
        )
        db.session.add(principal)
        db.session.flush()


def _migrate_legacy_hits():
    inspector = inspect(db.engine)
    tables = set(inspector.get_table_names())
    if "memberships" not in tables:
        return
    memberships = db.session.execute(
        text("SELECT workspace_id, user_id FROM memberships WHERE role = 'owner'")
    ).all()
    for workspace_id, user_id in memberships:
        legacy_hits = Hit.query.filter_by(user_id=user_id).all()
        for old in legacy_hits:
            exists_query = WorkspaceHit.query.filter_by(
                workspace_id=workspace_id, org=old.org, app=old.app
            )
            if old.request_id:
                exists_query = exists_query.filter_by(request_id=old.request_id)
            else:
                exists_query = exists_query.filter_by(
                    at=old.at, method=old.method, path=old.path
                )
            exists = exists_query.first()
            if exists:
                continue
            db.session.add(
                WorkspaceHit(
                    workspace_id=workspace_id,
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
    db.session.commit()


def ensure_fly_org_workspace(org):
    """Return a stable storage partition for one Fly organization."""
    normalized_org = str(org).strip().lower()
    existing = (
        WorkspaceFlyOrganization.query.filter_by(org=normalized_org)
        .order_by(WorkspaceFlyOrganization.workspace_id)
        .first()
    )
    if existing:
        if not WorkspaceActiveFlyOrganization.query.filter_by(
            workspace_id=existing.workspace_id
        ).first():
            db.session.add(
                WorkspaceActiveFlyOrganization(
                    workspace_id=existing.workspace_id, org=normalized_org
                )
            )
            db.session.commit()
        return existing.workspace_id
    active = WorkspaceActiveFlyOrganization.query.filter_by(org=normalized_org).first()
    if active:
        db.session.add(
            WorkspaceFlyOrganization(
                workspace_id=active.workspace_id,
                org=normalized_org,
                created_at=time.time(),
            )
        )
        db.session.commit()
        return active.workspace_id

    _ensure_system_owner()
    workspace_id = "fly-org-" + hashlib.sha256(normalized_org.encode()).hexdigest()[:40]
    if not db.session.get(Workspace, workspace_id):
        db.session.add(
            Workspace(
                id=workspace_id,
                name=f"Fly organization: {normalized_org}"[:80],
                owner_id=SYSTEM_OWNER_ID,
                created_at=time.time(),
            )
        )
    db.session.add(
        WorkspaceActiveFlyOrganization(workspace_id=workspace_id, org=normalized_org)
    )
    db.session.add(
        WorkspaceFlyOrganization(
            workspace_id=workspace_id,
            org=normalized_org,
            created_at=time.time(),
        )
    )
    db.session.commit()
    return workspace_id
