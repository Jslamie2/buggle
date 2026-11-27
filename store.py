"""Compatibility facade for domain-specific SQLAlchemy repositories.

New code should import from the relevant ``repositories`` module. Existing
route/service imports can keep using ``store`` while they are migrated.
"""
from repositories.core import init_db
from repositories.authentication import (
    create_auth_token,
    consume_auth_token,
    verify_email_token,
    reset_password_token,
    mark_email_verified,
    increment_session_version,
    create_user,
    get_user,
    get_user_by_email,
    allow_auth_attempt,
    login_locked,
    record_login_failure,
    clear_login_failures,
)
from repositories.workspaces import (
    list_workspaces,
    list_pending_invites,
    get_workspace,
    workspace_role,
    create_workspace,
    list_workspace_members,
    create_workspace_invite,
    get_workspace_invite,
    accept_workspace_invite,
    delete_workspace_member,
)
from repositories.fly_connections import (
    get_workspace_connection,
    save_workspace_connection,
    delete_workspace_connection,
    save_fly_connection,
    get_fly_connection,
    delete_fly_connection,
)
from repositories.sdk_installations import (
    save_workspace_installation,
    find_workspace_installation,
    list_workspace_installations,
    delete_workspace_installation,
    save_installation,
    find_installation,
    list_installations,
    delete_installation,
)
from repositories.telemetry import (
    add_workspace_hit,
    get_workspace_hits,
    add_hit,
    get_hits,
)
from repositories.notifications import (
    get_telegram_connection,
    save_telegram_connection,
    delete_telegram_connection,
    notification_already_sent,
    record_notification,
)
from repositories.blog import list_blog_posts, get_blog_post, create_blog_post
