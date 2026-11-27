"""Workspace membership, invitation, and role endpoints."""
import re
import secrets
import time
from urllib.parse import urlencode
from flask import Blueprint, g, jsonify, redirect, request, session
from config import FRONTEND_URL, MAIL_FROM, SMTP_HOST
from bugle.services import send_email


from repositories import (
    authentication as auth_repo,
    workspaces as workspace_repo,
    fly_connections as fly_repo,
)

bp = Blueprint("workspaces", __name__)


@bp.get("/api/workspaces")
def workspaces():
    return jsonify(
        {
            "workspaces": workspace_repo.list_workspaces(g.user["id"]),
            "active_workspace_id": g.workspace_id,
        }
    )


@bp.post("/api/workspaces")
def create_workspace():
    name = str((request.get_json(silent=True) or {}).get("name", "")).strip()
    if len(name) < 2 or len(name) > 80:
        return jsonify({"error": "workspace name must be 2 to 80 characters"}), 400
    workspace = workspace_repo.create_workspace(g.user["id"], name)
    session["workspace_id"] = workspace["id"]
    return (
        jsonify({"workspace": workspace, "active_workspace_id": workspace["id"]}),
        201,
    )


@bp.post("/api/workspaces/active")
def set_active_workspace():
    wid = str((request.get_json(silent=True) or {}).get("workspace_id", ""))
    role = workspace_repo.workspace_role(wid, g.user["id"])
    if not role:
        return jsonify({"error": "workspace not found for this account"}), 404
    session["workspace_id"] = wid
    return jsonify(
        {
            "active_workspace_id": wid,
            "role": role,
            "fly_connected": bool(fly_repo.get_workspace_connection(wid)),
        }
    )


@bp.get("/api/workspaces/<workspace_id>/members")
def workspace_members(workspace_id):
    if not workspace_repo.workspace_role(workspace_id, g.user["id"]):
        return jsonify({"error": "workspace not found for this account"}), 404
    return jsonify({"members": workspace_repo.list_workspace_members(workspace_id)})


@bp.post("/api/workspaces/<workspace_id>/invites")
def invite_to_workspace(workspace_id):
    role = workspace_repo.workspace_role(workspace_id, g.user["id"])
    if role not in {"owner", "admin"}:
        return jsonify({"error": "workspace admin permission required"}), 403
    body = request.get_json(silent=True) or {}
    email = str(body.get("email", "")).strip().lower()
    invite_role = str(body.get("role", "member"))
    if len(email) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        return jsonify({"error": "enter a valid email address"}), 400
    if invite_role not in {"admin", "member"}:
        return jsonify({"error": "invite role must be admin or member"}), 400
    if invite_role == "admin" and role != "owner":
        return jsonify({"error": "only the workspace owner can invite admins"}), 403
    existing = auth_repo.get_user_by_email(email)
    if existing and workspace_repo.workspace_role(workspace_id, existing["id"]):
        return jsonify({"error": "that user is already a workspace member"}), 409
    if not (FRONTEND_URL and SMTP_HOST and MAIL_FROM):
        return jsonify({"error": "email delivery is not configured"}), 503
    token = secrets.token_urlsafe(40)
    workspace_repo.create_workspace_invite(
        workspace_id, email, invite_role, g.user["id"], token, time.time() + 7 * 86400
    )
    workspace = workspace_repo.get_workspace(workspace_id)
    link = f"{FRONTEND_URL}/invite?{urlencode({'token': token})}"
    try:
        send_email(
            email,
            f"Join {workspace['name']} on Bugle",
            f"{g.user['email']} invited you to join {workspace['name']} as {invite_role}.\n\nAccept invitation:\n{link}\n\nThis link expires in 7 days.\n",
        )
    except Exception:
        return (
            jsonify(
                {
                    "error": "invitation was created but email could not be sent; retry the invite"
                }
            ),
            503,
        )
    return (
        jsonify(
            {
                "ok": True,
                "email": email,
                "role": invite_role,
                "message": "Invitation email sent; expires in 7 days.",
            }
        ),
        201,
    )


@bp.get("/api/workspaces/invitations")
def my_workspace_invitations():
    return jsonify(
        {"invitations": workspace_repo.list_pending_invites(g.user["email"])}
    )


@bp.get("/invite")
def invite_page():
    if not FRONTEND_URL:
        return jsonify({"error": "frontend is hosted separately; set BUGLE_FRONTEND_URL"}), 503
    token = request.args.get("token", "")
    suffix = f"?{urlencode({'token': token})}" if token else ""
    return redirect(f"{FRONTEND_URL}/invite{suffix}")


@bp.post("/api/workspaces/accept-invite")
def accept_workspace_invite():
    token = str((request.get_json(silent=True) or {}).get("token", ""))
    wid = workspace_repo.accept_workspace_invite(token, g.user["id"], g.user["email"])
    if not wid:
        return (
            jsonify(
                {
                    "error": "invitation is invalid, expired, or addressed to another email"
                }
            ),
            400,
        )
    session["workspace_id"] = wid
    return jsonify({"ok": True, "workspace_id": wid})


@bp.delete("/api/workspaces/<workspace_id>/members/<member_id>")
def remove_workspace_member(workspace_id, member_id):
    actor = workspace_repo.workspace_role(workspace_id, g.user["id"])
    target = workspace_repo.workspace_role(workspace_id, member_id)
    if actor not in {"owner", "admin"}:
        return jsonify({"error": "workspace admin permission required"}), 403
    if not target:
        return jsonify({"error": "member not found"}), 404
    if target == "owner":
        return jsonify({"error": "workspace owner cannot be removed"}), 400
    if actor == "admin" and target == "admin":
        return jsonify({"error": "only the owner can remove another admin"}), 403
    workspace_repo.delete_workspace_member(workspace_id, member_id)
    return jsonify({"removed": True})
