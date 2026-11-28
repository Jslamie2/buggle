# Frontend handoff: request rates and machine load cards

`GET /api/hits` now returns rolling 60-second counts in addition to its existing
`last_minute` and `hits` fields:

- `requests_per_minute[app]` has `{ user, browser, total }` counts for the app.
- `machine_requests_per_minute[app][machine_id]` has the same counts for each
  machine. A missing machine entry means zero reported requests in the window.
- `last_minute[app]` remains available for compatibility and equals the app's
  `total` count.

Summary cards can load timestamped history from
`GET /api/summary/history?app=<app-name>`. It returns up to 50 entries newest
first as `{ app, history: [{ app, title, health, whatHappened, fix, createdAt }] }`.
For the history dropdown, show only each entry's `title`; when selected, show
that entry's `whatHappened`, `fix`, and date from `createdAt`. The current
summary response also includes `title`, `health`, and `createdAt`. Render health
`unknown` as unknown; it means the diagnoser could not establish health from
available evidence. Each newly persisted Fly log batch can queue a summary/fix
refresh; jobs are coalesced while one is active and have a 10-second cooldown
per app and organization. Poll summary/history every few seconds so the card
can display a new entry once its diagnosis completes. Every result is saved in
the database; the summary endpoint reads the latest saved result directly.

## Blogger agent results

The backend calls the Blogger agent once per minute per app and organization
with recent redacted logs (up to 60,000 characters) and a concise diagnosis
(up to 500 characters). Its scheduled calls also include organization-scoped
request rates (`user`, `browser`, `total`) plus status and latency aggregates
for the last minute and hour. The Diagnoser receives those same telemetry
signals alongside logs in its app context. Read saved Blogger results from
`GET /api/blogger/drafts?app=<app-name>`, which returns
`{ app, drafts: [{ id, app, createdAt, result }] }` (up to 50, newest first).
`result` preserves the Blogger agent's JSON, including fields such as
`blogworthy`, `verdict`, `state`, and `post`. Show draft state and post details
when present; a false/missing `blogworthy` or missing `post` means there is no
draft to present. These are private pending drafts, not published blog posts.
Refresh the endpoint about once per minute. Do not assume every response has
the same keys; the agent can return non-blogworthy decisions or error details.

## Agent chat API

Use `GET /api/agents` to populate the agent selector; it returns
`{ agents: ["diagnoser", "blogger"] }`.
Send each message to `POST /api/agents/chat` with
`{ agent, app, message, history }`, where `history` is an optional array of up
to 6 recent `{ role: "user" | "assistant", content }` turns. The backend adds
the selected app's current logs and request signals before calling the chosen
agent. Success responses have `{ agent, app, message, reply }`: render `message`
as the natural-language chat response and keep `reply` for structured details
(diagnosis fields or Blogger draft state). A Blogger response with
`reply.blogworthy: false` is a successful “no post” decision, not an API error.
Keep the returned `message` in chat history as assistant content so the next
turn has context; these agent chat turns are held by the client and are not
stored by this endpoint. Error responses include `message` and `error`; an
upstream response may also include `upstreamStatus` and raw `reply`. The request
requires the signed-in dashboard session and its
`X-CSRF-Token`; oversized messages (>2,000 characters), missing apps in a
multi-app workspace, and unavailable agent services return errors. Calls are
synchronous and may take up to 120 seconds; keep a loading state visible and
allow that request timeout on the client.

`browser` counts only safe-method (`GET`/`HEAD`) dashboard polling and async
status reads currently served by `/api/apps`, `/api/hits`, `/api/health`,
`/api/summary`, `/api/summary/*`, `/api/logs/*`, `/api/chat/*`, and
`/api/blogger/drafts`. Mutating
requests such as `POST /api/auth/login`, chat submissions, and other
click-triggered API actions count as `user`, even when they share a path prefix
with a polling endpoint. Unknown app paths also default to `user`; the browser
classification is a narrow allowlist of known recurring dashboard reads rather
than a generic “all browser requests” category. If new dashboard polling APIs
are added, add their safe-method paths to that allowlist. Hit counts are
organization-scoped, so app-name collisions across Fly orgs do not mix their
signals. Historical rows created before organization tagging are unassigned
and are omitted from per-org counts rather than attributed speculatively.

For machine-card load coloring, use the machine's `user` rate so dashboard
polling does not make the monitored app look overloaded. Scale the whole card
through progressively stronger rose/red shades as that rate approaches an
app-specific overload threshold, and use solid red at/above the threshold.
Keep `browser` and `total` available for labels or diagnostics. The backend does
not yet choose an overload threshold; keep that calibration in the frontend.
