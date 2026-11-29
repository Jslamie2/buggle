# Bugle backend

Bugle serves the Fly.io dashboard API and receives request telemetry from
bugle-sdk. There is no Bugle account login. The dashboard keeps the active Fly
token in browser memory and sends it with `X-Fly-Token` and `X-Fly-Org`. After a
token validates, Bugle also stores an encrypted copy for organization features;
it never returns that stored token to the browser.

## Runtime configuration

Required:

- BUGLE_SESSION_SECRET: at least 32 characters; signs the CSRF session cookie.
- DATABASE_URL (or NEON_DATABASE_URL) for production, or BUGLE_DATABASE for
  local SQLite.
- UPSTASH_REDIS_REST_URL and UPSTASH_REDIS_REST_TOKEN for hot telemetry,
  Telegram link codes, and Sprite job queueing.
- BUGLE_ENCRYPTION_KEY, TELEGRAM_BOT_TOKEN, TELEGRAM_BOT_USERNAME,
  TELEGRAM_WEBHOOK_SECRET, and BUGGLE_API_SECRET for agent and Telegram flows.
- BUGLE_CORS_ORIGINS: comma-separated dashboard origins.

Optional:

- BUGLE_APPS_TTL: Fly app-list cache lifetime in seconds.
- BUGLE_LOG_POLL_SECONDS: saved-org log polling interval (minimum 15 seconds).
- BUGLE_COOKIE_SECURE and BUGLE_COOKIE_SAMESITE: CSRF cookie settings.

Install with pip install -r requirements.txt. Start locally with
flask --app app run --host 0.0.0.0 --port 8080 or use Gunicorn as configured
in the Dockerfile.

The site root (`/`) serves the standalone animated Buggle mascot page from
`templates/index.html`. It is the only HTML page; the rest of the application
is an API.

## Project layout

- `app.py`: creates the Flask app, applies request scoping and CORS, registers
  routes, and initializes the schema. Background jobs start only in the worker
  process group.
- `bugle/routes/`: HTTP handlers grouped by dashboard setup, Fly data,
  telemetry, and diagnosis summaries.
- `bugle/services.py`: Fly API calls and short-lived, organization-scoped
  caches.
- `bugle/fly_identity.py`: verifies the machine identity token used by SDK
  ingestion.
- `bugle/workers.py`: redacts and persists incoming logs, caches recent lines,
  queues Sprite pipeline jobs, polls saved Fly organizations, and applies data
  retention. Fly runs this on one worker machine, separate from web replicas.
- `worker_main.py`: keeps the worker process alive without opening an HTTP
  server.
- `bugle/context_builder.py`: assembles recent organization-scoped logs and
  request signals for diagnosis.
- `repositories/`: SQL queries and schema migration code. `core.py` handles
  schema setup; `observability.py` stores app snapshots, logs, and summaries;
  `telemetry.py` stores and aggregates SDK hits.
- `models.py` and `database.py`: SQLAlchemy table definitions and shared DB
  extension.
- `bugle/integrations/redis_rest.py`: the Upstash hot-cache and queue adapter.
- `tests/`: focused automated checks for SDK telemetry ingestion.

## Supported HTTP surface

| Method and route | Purpose |
|---|---|
| GET /api/auth/session | Issue the CSRF token and cookie; returns authenticated: false. |
| POST /api/fly/organizations | Discover `{slug, name, saved}` organizations from `{token}`. |
| GET /api/fly/organizations | Return the current scoped organization's saved status. |
| POST /api/fly/connection | Validate `{token, org}`, save it encrypted, and return `{connected, org, token_persisted, apps}`. |
| DELETE /api/fly/organizations/<org> | Remove the saved token while retaining telemetry history. |
| GET /api/health | Dashboard Live indicator. |
| GET /api/apps | Apps and machines with id, name, state, and region. |
| GET /api/hits | Recent SDK hits, last-minute totals, and app/machine request rates. |
| GET /api/logs/<app>?instance=<machine-id> | Fetch Fly logs, persist new lines, and queue diagnosis when new lines arrive. |
| GET /api/summary?app=<app> | Latest diagnosis. |
| GET /api/summary/history?app=<app> | Dated diagnosis history, newest first. |
| POST /api/hit | Ingest SDK telemetry authenticated with a Fly machine identity token. |
| POST /api/agents | Authenticated internal action dispatcher for Sprite agents. |
| POST /api/telegram/link, GET /api/telegram/link | Create a Telegram link or inspect its status. |
| DELETE /api/telegram/link | Disconnect the selected org's Telegram chat. |
| POST /api/telegram/webhook | Telegram's independently authenticated bot callback. |

The two Fly setup POSTs require X-CSRF-Token from /api/auth/session and its
cookie. CORS allows credentials and the Fly headers. Scoped dashboard requests
include X-Fly-Token and X-Fly-Org; the backend validates the org and derives
the storage partition from it. Switching changes the in-memory token and org;
disconnecting clears them in the browser and can remove the encrypted token via
the delete route.

## Telegram agent chat

Set Telegram's webhook to `https://buggle.fly.dev/api/telegram/webhook` and
configure the same webhook secret in `TELEGRAM_WEBHOOK_SECRET`. After linking
from the dashboard, a user sends `/diagnoser` or `/blogger` to select an agent,
then sends a normal message. The selection expires after 30 minutes; `/cancel`
clears it and `/help` lists the commands. If one Telegram chat is linked to
multiple organizations, choose the scope first with `/org <slug>`.

The webhook places chat messages onto the existing Upstash list
`bugle:sprite:jobs` as JSON like:

```json
{
  "type": "telegram_message",
  "workspace_id": "workspace-id",
  "org": "joe-slamie",
  "agent": "diagnoser",
  "chat_id": "123456789",
  "text": "Why is campus-connect returning 500 errors?",
  "received_at": 1796000000.0
}
```

The Sprite worker should use `workspace_id`, `org`, and the message text to
load relevant app context, then reply using the internal action dispatcher:

```http
POST /api/agents
Authorization: Bearer <BUGGLE_API_SECRET>
Content-Type: application/json
```

```json
{
  "action": "send_message",
  "workspace_id": "workspace-id",
  "payload": {
    "org": "joe-slamie",
    "text": "The app is returning 500s because ..."
  }
}
```

`send_message` delivers to the Telegram chat linked to that workspace and
organization. Telegram `update_id` values are deduplicated for seven days before
jobs are pushed, so webhook retries do not enqueue the same incoming message
again.

## Telemetry and diagnosis

The Python WSGI service wraps itself in BugleMiddleware but bypasses that
middleware for /api/hit to prevent recursive ingestion. SDK hits are stored in
SQL and deduplicated by request ID. App and machine rates are computed from
those persisted events; organic = total - browser, and only stable
user-scoped fingerprints count as distinct users.

The dashboard fetches logs with its current Fly token. The singleton worker
also polls saved Fly organizations. New log lines are redacted, deduplicated,
and persisted. New logs and SDK hits update bounded hot Redis data and enqueue
coalesced `run_pipeline` jobs for the Sprite worker. Sprite reads org-scoped
context through `/api/agents` and stores diagnoses and summaries through that
dispatcher. Neon remains durable; Redis values expire.

Fly's `app` process group handles HTTP only. The `worker` group polls saved org
logs and runs retention cleanup. Keep one `worker` machine to avoid duplicate
polls; scale the `app` group independently for web traffic. Locally, run
`python worker_main.py` in a separate terminal to enable the background poller.

## Persistence cleanup

Fly org tokens are stored only as Fernet ciphertext. Schema initialization
retains org mappings, SDK hits, app/machine snapshots, logs, Telegram links,
diagnoses, incidents, and summaries. See [AGENT_API.md](AGENT_API.md) for the
agent action registry, queue format, Telegram routes, and required settings.
