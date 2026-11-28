"""Flask application factory and shared request/security configuration."""

import secrets
from pathlib import Path

from flask import Flask, g, jsonify, redirect, request, session, url_for
from sqlalchemy import event
from werkzeug.exceptions import HTTPException
from bugle_sdk import BugleMiddleware

from config import (
    BUGLE_CORS_ORIGINS,
    COOKIE_SAMESITE,
    COOKIE_SECURE,
    DATABASE_PATH,
    NEON_DATABASE_URL,
    SESSION_SECRET,
)
from database import db
from repositories import authentication as auth_repo
from repositories import core as core_repo
from repositories import workspaces as workspace_repo
from bugle.workers import start_background_workers
from bugle.routes import (
    authentication,
    blog,
    fly,
    fixes,
    intelligence,
    notifications,
    sdk,
    workspaces,
)


def create_app(test_config=None):
    app = Flask(__name__)
    if NEON_DATABASE_URL:
        database_uri = NEON_DATABASE_URL.replace("postgres://", "postgresql+psycopg://", 1)
        if database_uri.startswith("postgresql://"):
            database_uri = database_uri.replace("postgresql://", "postgresql+psycopg://", 1)
        if "sslmode=" not in database_uri:
            database_uri += "&sslmode=require" if "?" in database_uri else "?sslmode=require"
        engine_options = {"pool_pre_ping": True}
    elif DATABASE_PATH == ":memory:":
        database_uri = "sqlite://"
        engine_options = {"connect_args": {"timeout": 15}}
    else:
        database_file = Path(DATABASE_PATH).resolve()
        database_file.parent.mkdir(parents=True, exist_ok=True)
        database_uri = "sqlite:///" + str(database_file)
        engine_options = {"connect_args": {"timeout": 15}}
    app.config.update(
        SECRET_KEY=SESSION_SECRET,
        SQLALCHEMY_DATABASE_URI=database_uri,
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        SQLALCHEMY_ENGINE_OPTIONS=engine_options,
        BUGLE_CORS_ORIGINS=BUGLE_CORS_ORIGINS,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SECURE=COOKIE_SECURE,
        SESSION_COOKIE_SAMESITE=COOKIE_SAMESITE,
        PERMANENT_SESSION_LIFETIME=60 * 60 * 24 * 30,
        MAX_CONTENT_LENGTH=16 * 1024,
    )
    if test_config:
        app.config.update(test_config)

    db.init_app(app)
    with app.app_context():
        if db.engine.dialect.name == "sqlite":

            @event.listens_for(db.engine, "connect")
            def enable_sqlite_foreign_keys(connection, _record):
                cursor = connection.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.close()

    @app.before_request
    def authenticate_request():
        if request.method == "OPTIONS":
            return "", 204

        g.user = None
        user_id = session.get("user_id")
        if user_id:
            g.user = auth_repo.get_user(user_id)
            if (
                g.user is None
                or not g.user["email_verified"]
                or session.get("session_version") != g.user["session_version"]
                or not auth_repo.valid_login_session(
                    user_id, session.get("server_session_id")
                )
            ):
                session.clear()
                g.user = None

        g.workspace_id = None
        g.workspace_role = None
        if g.user:
            memberships = workspace_repo.list_workspaces(g.user["id"])
            active_id = session.get("workspace_id")
            active = next((w for w in memberships if w["id"] == active_id), None)
            if active is None and memberships:
                active = memberships[0]
                session["workspace_id"] = active["id"]
            if active:
                g.workspace_id = active["id"]
                g.workspace_role = active["role"]

        public_paths = {
            "/setup",
            "/status",
            "/api/health",
            "/api/auth/signup",
            "/api/auth/login",
            "/api/auth/magic-link/request",
            "/api/auth/magic-link/verify",
            "/magic-link",
            "/api/auth/resend-verification",
            "/verify",
            "/api/auth/verify",
            "/api/auth/forgot-password",
            "/reset-password",
            "/api/auth/reset-password",
            "/invite",
            "/api/auth/logout",
            "/api/hit",
        }
        public_blog = request.path == "/api/blog" or request.path.startswith(
            "/api/blog/"
        )
        public_page = request.path == "/" or request.path.startswith("/static/")
        if (
            request.path not in public_paths
            and not public_blog
            and not public_page
            and request.endpoint
            not in {
                "fixes.create_fix",
                "fixes.agent_actions",
                "fixes.update_fix_result",
            }
            and g.user is None
        ):
            if request.path.startswith("/api/"):
                return jsonify({"error": "authentication required"}), 401
            return redirect(url_for("auth.setup"))

        csrf_exempt = {
            "/api/auth/signup",
            "/api/auth/login",
            "/api/auth/magic-link/request",
            "/api/auth/magic-link/verify",
            "/api/auth/resend-verification",
            "/api/auth/verify",
            "/api/auth/forgot-password",
            "/api/auth/reset-password",
            "/api/hit",
        }
        if (
            request.method in {"POST", "PUT", "PATCH", "DELETE"}
            and request.path not in csrf_exempt
            and not (request.path == "/api/blog" and request.method == "POST")
        ):
            expected = session.get("csrf_token", "")
            supplied = request.headers.get("X-CSRF-Token", "")
            if not expected or not secrets.compare_digest(expected, supplied):
                return jsonify({"error": "invalid CSRF token"}), 403

    @app.after_request
    def security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("Cache-Control", "no-store")
        allowed_origins = app.config.get("BUGLE_CORS_ORIGINS", [])
        origin = request.headers.get("Origin", "")
        if origin and ("*" in allowed_origins or origin in allowed_origins):
            # Reflect the caller's origin; "*" cannot be combined with credentials.
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Access-Control-Allow-Credentials"] = "true"
            response.headers["Access-Control-Allow-Headers"] = (
                request.headers.get("Access-Control-Request-Headers")
                or "Content-Type, Authorization, X-CSRF-Token, X-Buggle-Key"
            )
            response.headers[
                "Access-Control-Allow-Methods"
            ] = "GET, POST, PUT, PATCH, DELETE, OPTIONS"
            response.headers["Access-Control-Max-Age"] = "600"
            response.headers["Vary"] = "Origin"
        return response

    @app.errorhandler(HTTPException)
    def http_error(error):
        if request.path.startswith("/api/"):
            return jsonify({"error": error.description or "request failed"}), error.code
        return error

    @app.errorhandler(Exception)
    def internal_error(error):
        app.logger.exception("Unhandled request failure")
        if request.path.startswith("/api/"):
            return jsonify({"error": "internal server error"}), 500
        return "Internal server error", 500

    for blueprint in (
        authentication.bp,
        workspaces.bp,
        fly.bp,
        sdk.bp,
        intelligence.bp,
        blog.bp,
        notifications.bp,
        fixes.bp,
    ):
        app.register_blueprint(blueprint)

    app.config.setdefault("BUGLE_CORS_ORIGINS", [])
    with app.app_context():
        core_repo.init_db()
    if not app.testing:
        start_background_workers(app)
    return app


app = create_app()
_app_wsgi = app.wsgi_app
_bugle_sdk_wsgi = BugleMiddleware(_app_wsgi)


def _skip_bugle_ingestion_wsgi(environ, start_response):
    # The published SDK currently reports every path, including its own ingest
    # endpoint. Keep Bugle's telemetry receiver out of that loop.
    if environ.get("PATH_INFO") == "/api/hit":
        return _app_wsgi(environ, start_response)
    return _bugle_sdk_wsgi(environ, start_response)


app.wsgi_app = _skip_bugle_ingestion_wsgi

if __name__ == "__main__":
    from config import PORT

    app.run(host="0.0.0.0", port=PORT)
