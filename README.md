# Buggle

Bugle is a Flask service and Fly.io dashboard. Its backend stores account and
workspace data in Flask-SQLAlchemy, durable telemetry in Neon Postgres, and hot
caches and asynchronous Claude jobs in Upstash Redis. `app.py` is the application
factory and keeps route registration small; domain endpoints live in named
Blueprint folders under `bugle/routes/`, persistence lives in `repositories/`,
and the ORM schema is in `models.py`.

## Runtime setup

Install dependencies and create persistent secrets:

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(48))'
.venv/bin/python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'
```

Configure Sprite secrets (never commit them):

```text
BUGLE_SESSION_SECRET=<random session secret, at least 32 characters>
BUGLE_ENCRYPTION_KEY=<Fernet key>
NEON_DATABASE_URL=<Neon PostgreSQL TLS connection string>
UPSTASH_REDIS_REST_URL=<Upstash HTTPS REST URL>
UPSTASH_REDIS_REST_TOKEN=<Upstash REST token>
BUGLE_AGENT_KEY=<separate secret for the Sprite fix agent>
BUGLE_CLAUDE_TARGET=local
CLAUDE_BIN=claude
PORT=8080
BUGLE_COOKIE_SECURE=true
```

The full database connection string is read from `NEON_DATABASE_URL` and is
never logged. `NEON_DATABASE_URL` is the application connection; a Neon
management connector is not needed at runtime. The Fly Machines, Fly logs, and
GitHub connector IDs are available in `config.py`, but the gateway's invocation
URL and request/response protocol were not supplied. Those API calls remain an
integration boundary; configure and implement that adapter once the gateway
contract is available. The current customer Fly-connection endpoints still use
workspace-scoped encrypted Fly tokens.

Run locally with `BUGLE_COOKIE_SECURE=false`, the Neon and Upstash values, and a
local Claude CLI (or use the stub test below). Without `NEON_DATABASE_URL`, the
app falls back to `BUGLE_DATABASE` SQLite for development. Without Upstash, the
dashboard and SDK persistence can still use SQL, but queued Claude work is
unavailable. On the Sprite, run the WSGI service on port 8080:

```sh
.venv/bin/gunicorn --bind 0.0.0.0:${PORT:-8080} --workers 2 app:app
```

The Flask service is API-only; the browser frontend is hosted separately. Set
`BUGLE_FRONTEND_URL` to that frontend origin so `/` and `/setup` redirect there
and email actions link to its `/verify`, `/magic-link`, `/reset-password`, and
`/invite` routes. Configure SMTP (`BUGLE_EMAIL_VERIFICATION=true`,
`BUGLE_FRONTEND_URL`, `BUGLE_SMTP_HOST`, and `BUGLE_MAIL_FROM`) before enabling
signup verification. Keep `BUGLE_SESSION_SECRET` and `BUGLE_ENCRYPTION_KEY`
stable across restarts.

## SDK ingestion

Both SDKs send the same event envelope to `POST /api/hit`. On a Fly machine they
authenticate with a Fly-signed identity token (`POST /v1/tokens/oidc` over
`/.fly/api`, audience `bugle`) sent as `Authorization: Bearer <token>`. Bugle
verifies the signature against `https://oidc.fly.io/<org>`, and takes the org,
app and machine from the token, never from the request body. A hit is stored
only for workspaces whose active org matches the token's org and that have the
app synced. No key or per-app setting is needed in the monitored app.

`BUGLE_INGESTION_KEY` is now optional: if set, a request with a matching
`X-Buggle-Key` is accepted as a fallback for non-Fly local testing.

Hits are stored durably before the request succeeds, and Redis maintains
70-second hit counters when configured. SDK transport errors do not change the
monitored app's response.

The SDKs live in a separate project, `../bugle-sdk` (Python in `python/`,
Express middleware in `typescript/`). See its README for bundling and local
install. Users only register the middleware once at the app's WSGI or Express
entry point (`BUGLE_URL` is only needed if the SDK has no built-in default).

## Logs, context, and Claude jobs

The background poller reads configured workspace Fly connections every five
seconds, deduplicates log rows by timestamp and message, stores logs in Neon,
and updates Redis's short-lived latest-log cache. Log polling requires a working
Fly connector adapter. The dashboard polls; this implementation uses neither
WebSockets nor SSE.

`build_context()` is shared by chat and summary jobs. It assembles the system
prompt, app snapshot, hit aggregates, errors-first logs, fresh summary, optional
repository files, recent chat, and open fixes in a fixed order with an estimated
10,000-token budget. Repository file reads use an injected provider; the GitHub
gateway protocol must be supplied before that provider can be connected.

Chat and summary refresh return `202` with a job ID, enqueue in Redis, and are
processed by a Flask worker thread. Claude is invoked as an argument list with
the prompt on stdin, `shell=False`, and a 120-second timeout. Configure
`BUGLE_CLAUDE_TARGET=local` and install Claude Code on the same host as Flask.
The `sprite` target invokes `sprite exec -s bugle --stdin -- claude ...` for
manual smoke checks; the backend worker intentionally uses its local binary.
Jobs expire from Redis after one hour. Identical chat questions are cached for
10 minutes, summaries for 120 seconds, and nightly cleanup purges expired SQL
rows (hits after 30 days, logs after 7 days, chat after 90 days).

The Sprite fix agent is separate from Flask. It can submit labeled
`bugle-fix/*` branch proposals and poll for reviewed actions. Flask checks the
label and branch before queuing accept/reject actions; the separate agent is
responsible for GitHub merge/close operations and reporting their results.
Accepting a proposal does not deploy it. Configure `BUGLE_AGENT_KEY` separately
from the optional SDK fallback key. The weekly infra advisor is not implemented; only
its future `advisor_notes` table exists.

## HTTP API

Browser writes require the CSRF token from `GET /api/auth/session` in
`X-CSRF-Token`. Workspace endpoints require a signed-in member; admin actions
require an owner/admin.

| Method and path | Purpose |
|---|---|
| `GET /api/health` | Service health |
| `GET /api/auth/session` | Session, CSRF token, and workspaces |
| `POST /api/auth/signup`, `/api/auth/login` | Create account or sign in |
| `POST /api/auth/logout` | Sign out |
| `/api/auth/{verify,magic-link,forgot-password,reset-password}*` | Email verification and account recovery |
| `GET/POST/DELETE /api/workspaces...` | List/create/switch workspaces, invites, and membership |
| `GET/POST/PUT/DELETE /api/fly/connection` | Read, add, switch, or disconnect workspace Fly organizations. `POST` accepts `{ "token": "FlyV1 ..." }` and optionally `org` when selecting among multiple organizations; it validates and saves that org-scoped token encrypted, then returns `{ "org": "slug" }`. `PUT` with `{ "org": "slug" }` switches the active saved organization. |
| `GET/POST /api/fly/organizations`, `DELETE /api/fly/organizations/<slug>` | `GET` lists saved workspace organizations and active selection; `POST` discovers organizations visible to `{ "token": "FlyV1 ..." }` without saving; `DELETE` removes a saved org token. |
| `GET /api/apps` | Synced Fly apps and machines |
| `PUT /api/apps/<app>/repo` | Set app-to-repository mapping and default branch |
| `GET /api/traffic` and `/api/traffic/<app>` | Fly traffic totals and time series |
| `GET /api/logs/<app>` | Recent persisted app logs |
| `POST /api/restart/<app>/<machine>` | Restart a machine (requires Fly write access) |
| `GET /api/hits` | Workspace SDK events and last-minute counters |
| `GET /api/installations` | List apps and whether each has received SDK hits in the last 24h |
| `POST /api/hit` | Store an SDK event; requires a Fly identity token (`Authorization: Bearer`), or `X-Buggle-Key` if the optional fallback is set |
| `GET /api/summary?app=<app>` | Return cached or latest saved summary |
| `POST /api/summary/refresh` | Queue a summary job; returns `202` and `jobId` |
| `POST /api/chat` | Queue `{app, question}`; returns `202` and `jobId` |
| `GET /api/chat/<jobId>` | Read queued/running/completed/failed job status |
| `GET /api/fixes` | List fix proposals in the active workspace |
| `POST /api/fixes` | Sprite agent submits a labeled PR proposal |
| `GET /api/fixes/agent-actions?workspaceId=<id>` | Agent polls approved merge/close actions |
| `POST /api/fixes/<id>/accept` or `/reject` | Admin queues an idempotent review action |
| `POST /api/fixes/<id>/agent-result` | Agent reports merged/closed/failed outcome |
| `GET/POST/DELETE /api/connectors/telegram` | Read, configure, or remove Telegram connection |
| `GET /api/blog` and `/api/blog/<slug>` | Public blog reads (blog integration remains paused) |
| `POST /api/blog` | Existing agent-authenticated blog publishing endpoint |

## Local checks

The Claude plumbing test uses the checked-in fake CLI and costs nothing:

```sh
python -m unittest tests.test_context_and_claude
```

For a real CLI smoke check, install Claude Code on the same machine as the
service, then run `python claude_smoke_test.py`. Deploy only after local and
Sprite checks pass.
