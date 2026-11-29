"""Issue the dashboard CSRF token and expose a lightweight health check."""

import secrets

from flask import Blueprint, g, jsonify, session

from bugle.services import connected_org

bp = Blueprint("bootstrap", __name__)


@bp.get("/api/auth/session")
def auth_session():
    """Create a CSRF cookie for Fly setup requests; there is no user login."""
    csrf_token = session.setdefault("csrf_token", secrets.token_urlsafe(32))
    return jsonify(
        {
            "authenticated": False,
            "auth_mode": "fly-token",
            "csrf_token": csrf_token,
            "fly_connected": bool(g.get("fly_token") and connected_org()),
            "org": connected_org(),
        }
    )


@bp.get("/api/health")
def health():
    """Return success when the Flask process can serve dashboard requests."""
    return jsonify({"ok": True, "mode": "direct"})
