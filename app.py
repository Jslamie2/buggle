"""Flask application factory and shared request/security configuration."""

import re
import secrets
import os
from pathlib import Path

from flask import Flask, g, jsonify, render_template, request, send_file, session
from sqlalchemy import event
from werkzeug.exceptions import HTTPException
from bugle_sdk import BugleMiddleware

from config import (
    BUGLE_CORS_ORIGINS,
    COOKIE_SAMESITE,
    COOKIE_SECURE,
    DATABASE_PATH,
    NEON_DATABASE_URL,
    BUGLE_SESSION_SECRET,
)
from database import db, ma
from repositories import core as core_repo
from bugle.workers import start_background_workers
from bugle.services import validate_fly_org_token
from bugle.routes.bootstrap import bp as bootstrap_bp
from bugle.routes.agents import bp as agents_bp
from bugle.routes.fly import bp as fly_bp
from bugle.routes.intelligence import bp as intelligence_bp
from bugle.routes.sdk import bp as sdk_bp
from bugle.routes.telegram import bp as telegram_bp


def create_app(test_config=None):
    app = Flask(__name__, static_folder=None)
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
        SECRET_KEY=BUGLE_SESSION_SECRET,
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
    ma.init_app(app)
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

        g.workspace_id = None
        g.fly_token = None
        g.fly_org = None
        legacy_session_keys = (
            "user_id",
            "session_version",
            "server_session_id",
            "workspace_id",
        )
        for session_key in legacy_session_keys:
            session.pop(session_key, None)

        if request.endpoint is None:
            return jsonify({"error": "not found"}), 404
        public_requests = {
            ("GET", "/api/auth/session"),
            ("GET", "/api/health"),
            ("POST", "/api/hit"),
            ("POST", "/api/fly/organizations"),
            ("POST", "/api/fly/connection"),
            ("POST", "/api/agents"),
            ("POST", "/api/telegram/webhook"),
        }
        fly_token = request.headers.get("X-Fly-Token", "").strip()
        fly_org = request.headers.get("X-Fly-Org", "").strip()
        if len(fly_token) > 8192:
            return jsonify({"error": "Fly token exceeds 8192 characters"}), 400
        if bool(fly_token) != bool(fly_org):
            return jsonify({"error": "send both X-Fly-Token and X-Fly-Org"}), 400
        if fly_token and fly_org:
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}", fly_org):
                return jsonify({"error": "invalid Fly organization slug"}), 400
            valid, status, detail = validate_fly_org_token(fly_token, fly_org)
            if not valid:
                return jsonify({"error": detail, "code": "fly_token_required"}), status
            g.fly_token = fly_token
            g.fly_org = fly_org.lower()
            g.workspace_id = core_repo.ensure_fly_org_workspace(g.fly_org)

        no_fly_required = (request.method, request.path) in public_requests
        if request.path.startswith("/api/") and not no_fly_required and not g.fly_token:
            return jsonify({
                "error": "Fly organization token required for this request",
                "code": "fly_token_required",
            }), 401
        if (
            request.method in {"POST", "PUT", "PATCH", "DELETE"}
            and (
                request.path
                in {
                    "/api/fly/organizations",
                    "/api/fly/connection",
                    "/api/telegram/link",
                }
                or (
                    request.method == "DELETE"
                    and request.path.startswith("/api/fly/organizations/")
                )
            )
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
                or "Content-Type, Authorization, X-CSRF-Token, X-Fly-Token, X-Fly-Org"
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

    @app.get("/")
    def home():
        """Render the standalone Buggle mascot page at the site root."""
        return render_template("index.html")

    @app.get("/favicon.svg")
    def favicon():
        """Serve the Buggle beetle avatar as the browser tab icon."""
        icon_path = Path(__file__).resolve().parent / "static" / "favicon.svg"
        return send_file(icon_path, mimetype="image/svg+xml", max_age=86400)

    @app.errorhandler(Exception)
    def internal_error(error):
        app.logger.exception("Unhandled request failure")
        if request.path.startswith("/api/"):
            return jsonify({"error": "internal server error"}), 500
        return "Internal server error", 500

    for blueprint in (
        bootstrap_bp,
        fly_bp,
        sdk_bp,
        intelligence_bp,
        agents_bp,
        telegram_bp,
    ):
        app.register_blueprint(blueprint)

    app.config.setdefault("BUGLE_CORS_ORIGINS", [])
    with app.app_context():
        core_repo.init_db()
    process_role = os.environ.get("BUGLE_PROCESS_ROLE", "web").strip().lower()
    if not app.testing and process_role == "worker":
        app.logger.info("Starting Bugle background worker role")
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
