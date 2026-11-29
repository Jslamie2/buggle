# Bugle backend

Bugle serves the Fly.io dashboard API and receives request telemetry from
bugle-sdk. The dashboard uses Fly organization tokens as request-scoped
credentials; there is no Bugle account login. Tokens stay in browser memory and
are sent as X-Fly-Token and X-Fly-Org.

## Runtime configuration

Required:

- BUGLE_SESSION_SECRET: at least 32 characters; signs the CSRF session cookie.
- NEON_DATABASE_URL for production, or BUGLE_DATABASE for local SQLite.
- UPSTASH_REDIS_REST_URL and UPSTASH_REDIS_REST_TOKEN for durable diagnosis
  queueing.
- BUGLE_CORS_ORIGINS: comma-separated dashboard origins.

Optional:

- BUGGLE_DIAGNOSER_URL: defaults to the hosted Buggle diagnoser endpoint.
- BUGLE_APPS_TTL: Fly app-list cache lifetime in seconds.
- BUGLE_COOKIE_SECURE and BUGLE_COOKIE_SAMESITE: CSRF cookie settings.

Install with pip install -r requirements.txt. Start locally with
flask --app app run --host 0.0.0.0 --port 8080 or use Gunicorn as configured
in the Dockerfile.

The site root (`/`) serves the standalone animated Buggle mascot page from
`templates/index.html`. It is the only HTML page; the rest of the application
is an API.

## Project layout

- `app.py`: creates the Flask app, applies request scoping and CORS, registers
  routes, initializes the schema, and starts the background workers.
- `bugle/routes/`: HTTP handlers grouped by dashboard setup, Fly data,
  telemetry, and diagnosis summaries.
- `bugle/services.py`: Fly API calls and short-lived, organization-scoped
  caches.
- `bugle/fly_identity.py`: verifies the machine identity token used by SDK
  ingestion.
- `bugle/workers.py`: persists incoming logs, queues diagnosis jobs, calls the
  diagnoser, and applies data retention.
- `bugle/context_builder.py`: assembles recent organization-scoped logs and
  request signals for diagnosis.
- `repositories/`: SQL queries and schema migration code. `core.py` handles
  schema setup; `observability.py` stores app snapshots, logs, and summaries;
  `telemetry.py` stores and aggregates SDK hits.
- `models.py` and `database.py`: SQLAlchemy table definitions and shared DB
  extension.
- `bugle/integrations/redis_rest.py`: the Upstash Redis queue adapter.
- `tests/`: focused automated checks for SDK telemetry ingestion.

## Supported HTTP surface

| Method and route | Purpose |
|---|---|
| GET /api/auth/session | Issue the CSRF token and cookie; returns authenticated: false. |
| POST /api/fly/organizations | Discover {slug, name} organizations from {token}. |
| POST /api/fly/connection | Validate {token, org}; returns {connected: true, org}. The token is not saved. |
| GET /api/health | Dashboard Live indicator. |
| GET /api/apps | Apps and machines with id, name, state, and region. |
| GET /api/hits | Recent SDK hits, last-minute totals, and app/machine request rates. |
| GET /api/logs/<app>?instance=<machine-id> | Fetch Fly logs, persist new lines, and queue diagnosis when new lines arrive. |
| GET /api/summary?app=<app> | Latest diagnosis. |
| GET /api/summary/history?app=<app> | Dated diagnosis history, newest first. |
| POST /api/hit | Ingest SDK telemetry authenticated with a Fly machine identity token. |

The two Fly setup POSTs require X-CSRF-Token from /api/auth/session and its
cookie. CORS allows credentials and the Fly headers. Scoped dashboard requests
include X-Fly-Token and X-Fly-Org; the backend validates the org and derives
the storage partition from it. Organization switching and disconnect happen in
the browser by changing or clearing its in-memory token.

## Telemetry and diagnosis

The Python WSGI service wraps itself in BugleMiddleware but bypasses that
middleware for /api/hit to prevent recursive ingestion. SDK hits are stored in
SQL and deduplicated by request ID. App and machine rates are computed from
those persisted events; organic = total - browser, and only stable
user-scoped fingerprints count as distinct users.

The dashboard fetches logs with its current Fly token. New log lines are
redacted, deduplicated, and persisted. Diagnosis jobs are coalesced per org and
app in Upstash Redis, then processed by the diagnosis worker using recent
org-scoped logs and SDK signals. Diagnoses are saved in SQL; summary history is
retained for the dashboard. Redis is used only for diagnosis queueing and its
short-lived duplicate-job locks. There is no background Fly poller.

## Persistence cleanup

On startup, schema initialization retains the tables needed for org mappings,
SDK hits, app/machine snapshots, logs, and diagnosis history. It clears legacy
Fly credentials and drops tables used only by retired account, workspace
management, Blogger, chat, fixes, publishing, and notification features. It
also removes former account rows, retaining only the non-login system owner
record required by existing workspace foreign keys.
