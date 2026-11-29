# Sprite agent and Telegram integration

Bugle is the public API and data owner. Sprite agents authenticate to the
internal dispatcher with a shared secret; they do not authenticate with a Fly
token. Dashboard routes and the Telegram webhook use separate authentication.

## Internal agent dispatcher

`POST /api/agents` requires `Authorization: Bearer <BUGGLE_API_SECRET>` and a
JSON body shaped as `{"action":"...","workspace_id":"...","payload":{...}}`.
The secret must match on Bugle and Sprite. Include `payload.org` if a workspace
has more than one organization. `run_pipeline` is a Redis job type, not an API
action.

| Action | Payload | Success result |
|---|---|---|
| `get_context` | `{ "app": "optional-app-name", "org": "optional-slug" }` | `{ "context": {...} }` with app snapshots, request signals, recent hits/logs, diagnosis history, summaries, and incidents. Omit `app` for a bounded context of up to 20 apps in the workspace. |
| `store_diagnosis` | `{ "app": "app-name", "diagnosis": {...} }` | Stores diagnosis, summary history, and an incident when a fingerprint is supplied; returns summary and diagnosis ID. |
| `store_summary` | `{ "app": "app-name", "summary": "...", "health": "...", "title": "...", "fix": "..." }` | Stores and returns the summary. |
| `send_message` | `{ "text": "message" }` | Sends the text to the linked Telegram chat. |
| `get_link_status` | `{}` | Returns whether the workspace has a linked chat. |

Malformed JSON or fields return `400`; missing/invalid bearer auth returns
`401`; an unknown action returns `400` and the action names; missing workspace
or org scope returns `404`; missing internal secret returns `503`; Telegram
delivery failures return `502`. If Telegram reports that the bot was blocked,
Bugle deletes the dead link and returns `410`. Never log authorization headers
or tokenized Bot API URLs.

## Sprite job queue

New SDK hits update hot Redis rates and latest-hit data, then enqueue a coalesced
`run_pipeline` job. Newly persisted logs are redacted, cached, and enqueue the
same job type. Jobs use the `bugle:sprite:jobs` list and this shape:

```json
{
  "type": "run_pipeline",
  "workspace_id": "...",
  "org": "...",
  "app": "...",
  "reason": "new_logs"
}
```

Hit jobs use `reason: "new_hit"`. Sprite consumes the queue, calls
`get_context`, diagnoses, and returns diagnosis or summary data through
`store_diagnosis` or `store_summary`. Jobs are coalesced per org/app for ten
seconds. Neon is durable; Redis values are bounded and expire.

Hot Redis keys use `bugle:hot:` and include workspace, org, and app. Hit
counters expire after two minutes, latest hits after one day, recent logs after
twelve hours, and latest summaries after one hour.

## Telegram routes

These browser routes use `X-Fly-Token` and `X-Fly-Org` for the selected org.
Mutating browser calls also require the CSRF cookie and `X-CSRF-Token`.

- `POST /api/telegram/link`: returns a one-use, ten-minute code and deep link.
- `GET /api/telegram/link`: returns connection status for the selected org.
- `DELETE /api/telegram/link`: disconnects the selected org's chat.
- `POST /api/telegram/webhook`: validates Telegram's
  `X-Telegram-Bot-Api-Secret-Token`, consumes a link code atomically, stores the
  chat link, and sends confirmation through the Bot API.

Telegram must be configured to call the public Fly URL once after the secret
is installed. Use the Bot API `setWebhook` method with
`https://buggle.fly.dev/api/telegram/webhook` as the URL and the environment's
`TELEGRAM_WEBHOOK_SECRET` as its `secret_token`. Keep the bot token and webhook
secret in the environment; do not put their values in a shell script or this
document.

Fly organization discovery returns `{slug, name, saved}`. A successful
`POST /api/fly/connection` validates the new token before replacing the saved
encrypted token, then returns `{connected, org, token_persisted: true, apps}`.
`GET /api/fly/organizations` reports the current scoped org; the browser
switches by selecting a discovered org and sending its token/org headers.
`DELETE /api/fly/organizations/<org>` clears the saved encrypted token while
keeping telemetry history. It requires the matching Fly headers and CSRF.

## Required settings

`DATABASE_URL` (or `NEON_DATABASE_URL`), `UPSTASH_REDIS_REST_URL`,
`UPSTASH_REDIS_REST_TOKEN`, `BUGLE_ENCRYPTION_KEY`, `TELEGRAM_BOT_TOKEN`,
`TELEGRAM_BOT_USERNAME`, `TELEGRAM_WEBHOOK_SECRET`, `BUGGLE_API_SECRET`,
`BUGLE_SESSION_SECRET`, and `BUGLE_CORS_ORIGINS` are read from the environment.
`BUGLE_LOG_POLL_SECONDS` optionally adjusts background log polling (default 30,
minimum 15).
Set secret values directly in the deployment environment; never commit them or
include them in responses or logs.
