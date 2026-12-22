# Automatic loads with n8n (PW-9)

After every session ends, Pit Wall loads it by itself: n8n calls the ingest service every
15 minutes, the service loads whatever is due, retries what is not ready yet, and n8n
sends an alert when a session is given up and asks for a debrief after each race.

```text
n8n: every 15 min ──► POST /schedule/tick ──► ingest service
                                               ├─ refresh the calendar (OpenF1)
                                               ├─ load the sessions that are due
                                               └─ reply: attempts, alerts, debriefs
n8n ◄────────────────────────────────────────── reply
 ├─ alerts   ──► POST to your ntfy topic (phone notification)
 └─ debriefs ──► POST DEBRIEF_URL (a stub workflow until PW-19)
```

## Start it

```bash
cp .env.example .env      # then set the values below
docker compose up -d --build
```

| Setting in `.env` | What it is |
| --- | --- |
| `INGEST_API_TOKEN` | Any long random string; n8n sends it to the service. |
| `PITWALL_ALERT_URL` | Your ntfy topic, e.g. `https://ntfy.sh/pitwall-<something-unguessable>`. Install the ntfy app and subscribe to the same topic. Empty: no alerts. |
| `PITWALL_DATABASE_URL` | Where to load. Empty: the local Postgres in the stack. Your Neon **writer** URL to load the hosted database. |
| `PITWALL_DEBRIEF_URL` | Where debrief requests go; the stub workflow by default. |

Open n8n at <http://localhost:5678> (create the local owner account the first time). The two
workflows, *Pit Wall: post-session loads* and *Pit Wall: debrief (stub until PW-19)*, are
already imported and published. Their executions show every tick.

`docker compose up` imports the workflows from `n8n/workflows/` again on every start: edit
them in the repo, not only in the n8n editor. To save a change made in the editor, export
it (*... > Download*) over the file in `n8n/workflows/`.

## When things load

| Rule | Default | Setting |
| --- | --- | --- |
| First attempt | 2 hours after the session ends | `SCHEDULE_FIRST_DELAY_MINUTES` |
| Retries (failed or partial data) | after 30 min, 1 h, 2 h, 4 h | `SCHEDULE_RETRY_MINUTES` |
| Given up | after the last retry fails: alert, session marked partial | |
| Debrief | after a Race finishes loading | |
| Loads per tick | 3 | `SCHEDULE_LOADS_PER_TICK` |

Retries count attempts, not hours: if the laptop sleeps through the night, the attempts
happen when it wakes up. Sessions loaded before (by hand or by a backfill) are not loaded
again.

## Look and act

```bash
curl http://localhost:8000/schedule?year=2026            # the calendar with each session's state
uv run pitwall-ingest schedule show --year 2026           # the same, as a table (local .env)
uv run pitwall-ingest schedule tick                       # one tick by hand, without n8n
uv run pitwall-ingest schedule reset --session-key 11396  # load again at the next tick
```

## Demo: replay a race night

The 2026 season is over, so nothing is due today. To replay a race night, let a tick
pretend it is a past time. The CLI always accepts `--now`; the HTTP endpoint only with
`SCHEDULE_ALLOW_CLOCK_OVERRIDE=true` in `.env`.

```bash
# The Mexico City GP weekend (1 November 2026).
uv run pitwall-ingest schedule tick --now 2026-11-01T18:00:00Z   # fills the calendar
uv run pitwall-ingest schedule show --year 2026                  # find the race's key and next attempt
uv run pitwall-ingest schedule reset --session-key <race key>    # if it was loaded before
uv run pitwall-ingest schedule tick --now 2026-11-02T02:00:00Z   # loads it and lists the debrief
```

Through the service and n8n's alert and debrief path, send the tick with a body:
`curl -X POST localhost:8000/schedule/tick -H "Authorization: Bearer $INGEST_API_TOKEN"
-H "Content-Type: application/json" -d '{"now": "2026-11-02T02:00:00Z"}'`. A reset puts a
session back to *due now*, so with the override a demo can be repeated.

## How it was checked

- The scheduling rules, the scheduler and the API are tested with fakes, and the store and a
  full tick on Postgres.
- Both workflows were imported, published and run in n8n 2.49.9 against stand-ins for the
  service and the alert topic: the tick carries the bearer token, a session given up
  becomes one ntfy message with title, priority and tags, a race reaches the debrief stub
  (HTTP 202), and with the service stopped exactly one outage alert was sent over several
  ticks.
