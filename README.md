# Bugle

Bugle is a Flask service and Fly.io dashboard. Its backend stores account and
workspace data in Flask-SQLAlchemy, durable telemetry in Neon Postgres, and
asynchronous jobs and status in Upstash Redis. `app.py` is the application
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

Hits are stored durably before the request succeeds. Request-rate endpoints
aggregate from the database; they do not write duplicate counters to Redis.
SDK transport errors do not change the monitored app's response. Hits include
an endpoint route label, a unique request ID, and a 64-character hexadecimal
fingerprint with a scope. The scope is `user` for an app-scoped pseudonymous
identity and `request` for a one-request fallback. Bugle deduplicates repeated
request IDs when storing hits and uses only `user`-scope fingerprints for the
distinct-user rate. Request-scope fingerprints are never counted as users. In
a rolling minute, `organic` is request volume (`total - browser`), `browser`
counts browser/realtime calls, `total` counts distinct request IDs, and
`unique_users` counts distinct non-browser user-scope fingerprints. The legacy
`user` rate aliases `unique_users`. A retried request ID is stored once. The
SDK never derives identity from IP or user-agent data; fingerprints are
telemetry labels only, not authentication credentials. Older SDKs that omit
`traffic_type` use a conservative fallback: `/socket.io` requests of any
method and known safe-method polling reads are classified as browser traffic.
New SDK clients can explicitly set `traffic_type: "browser"` for standard or
custom realtime/polling endpoints; `traffic_type: "user"` explicitly marks an
organic request and overrides that fallback. Flask apps can label custom
polling routes with `request.environ["bugle.traffic_type"] = "browser"`.

The SDKs live in a separate project, `../bugle-sdk` (Python in `python/`,
Express middleware in `typescript/`). See its README for bundling and local
install. Users only register the middleware once at the app's WSGI or Express
entry point (`BUGLE_URL` is only needed if the SDK has no built-in default).

## Logs, context, and Claude jobs

The background poller reads configured workspace Fly connections every five
seconds, deduplicates log rows by timestamp and message, and stores logs in
Neon. Redis is not used as a duplicate log cache. Log polling requires a working
Fly connector adapter. The dashboard polls; this implementation uses neither
WebSockets nor SSE.

`build_context()` is shared by chat and summary jobs. It assembles the system
prompt, app snapshot, hit aggregates, errors-first logs, fresh summary, optional
repository files, recent chat, and open fixes in a fixed order with an estimated
10,000-token budget. Repository file reads use an injected provider; the GitHub
gateway protocol must be supplied before that provider can be connected.

Chat and summary refresh return `202` with a job ID, enqueue in Redis, and are
processed by a Flask worker thread. Summary jobs POST recent log and telemetry
context as `{"text": ...}` to `BUGGLE_DIAGNOSER_URL`, defaulting to
`https://bugle-ban56.sprites.app/agents/buggle_diagnoser/diagnose`. Calls have
a 5-second connect timeout, a 120-second response timeout, and a 60,000
character input limit. The `health`, `summary`, `issues`, and `solution` fields
are validated and saved as timestamped history. New Fly log batches enqueue a
summary job with active-job coalescing and a 10-second cooldown per app and
organization. Summary and log
records are organization-scoped. `GET /api/summary/history?app=<name>` returns
the 50 newest summaries and fixes.

Once per minute per app and organization, the background poller sends up to
60,000 characters of recent redacted logs and a diagnosis capped at 500
characters to `BUGGLE_BLOGGER_URL`, defaulting to
`https://bugle-ban56.sprites.app/agent_blogger/draft`. The complete Blogger JSON
response is stored as a private draft decision; it is not published to the
public blog. `GET /api/blogger/drafts?app=<name>` returns the 50 newest results.
Draft results are retained for 90 days.

Chat still invokes Claude Code with the prompt on stdin, `shell=False`, and a
120-second timeout. Set `BUGGLE_CLAUDE_TARGET=local` only when Claude Code and
its credentials are installed in the same runtime as Flask. The `sprite`
target requires the Sprite CLI and its authentication in the Flask runtime.
The default Docker image installs neither CLI; summary generation uses the
remote diagnoser endpoint and does not require a local Claude CLI. Redis holds
queued jobs and short-lived status only; SQL is the source of truth for hits,
logs, and summary history. Jobs expire from Redis after one hour. Identical chat
questions are cached in SQL for 10 minutes, and nightly cleanup purges expired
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
| `GET /api/hits` | Org-scoped SDK events and rolling app/machine rates with `organic`, `browser`, `total`, and distinct-user (`unique_users`, legacy alias `user`) counts |
| `GET /api/installations` | List apps and whether each has received SDK hits in the last 24h |
| `POST /api/hit` | Store an SDK event and return its endpoint, request ID, fingerprint, scope, and traffic type; requires a Fly identity token (`Authorization: Bearer`), or `X-Buggle-Key` if the optional fallback is set |
| `GET /api/summary?app=<app>` | Return the latest saved summary |
| `GET /api/summary/history?app=<app>` | Return up to 50 timestamped summaries and fixes, newest first |
| `GET /api/blogger/drafts?app=<app>` | Return up to 50 private Blogger agent decisions/drafts, newest first |
| `POST /api/summary/refresh` | Queue a summary job; returns `202` and `jobId` |
| `GET /api/agents` | List the available `diagnoser` and `blogger` agents |
| `POST /api/agents/chat` | Send `{agent, app, message, history?}` with app logs/signals as context; returns `{agent, app, message, reply}` |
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
