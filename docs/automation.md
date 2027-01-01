# Automatic loads with n8n (PW-9)

This page explains what the automatic loading does, why it behaves the way it does, and
how to run and check it. If something looks odd, start with
[What you will see right now](#what-you-will-see-right-now).

## What it does, in one paragraph

After every F1 session, its data has to get from OpenF1 into the database before the rest
of Pit Wall (the MCP server, the strategist) can use it. Until now you did that by hand with
`pitwall-ingest load`. Now a timer does it: every 15 minutes n8n asks the ingest service
"anything to do?" (`POST /schedule/tick`). The service keeps a schedule: one row per session
of the season, saying when to load it and whether that worked. It loads what is due, writes
down the result, and answers with two lists: sessions it gave up on (n8n sends you a phone
notification) and races that just finished loading (n8n has the agent write a debrief:
[debriefs.md](debriefs.md)).

```text
n8n: every 15 min ──► POST /schedule/tick ──► ingest service
                                               ├─ 1. refresh the calendar from OpenF1
                                               ├─ 2. load the sessions that are due (max 3)
                                               └─ 3. reply: attempts, alerts, debriefs
n8n ◄────────────────────────────────────────── reply
 ├─ alerts   ──► your ntfy topic (phone notification)
 └─ debriefs ──► DEBRIEF_URL (the race debrief workflow, docs/debriefs.md)
```

n8n only keeps time and delivers messages. Everything else (the calendar, the attempts, the
retry rules) lives in the service and the database. Why: [ADR 7](adr/0007-scheduler-state-in-the-service-n8n-as-the-clock.md).

## A session's life

Every session of the calendar gets a row in the `scheduled_loads` table, in one of four states:

```text
                   ┌────────── ok ──────────► done
first seen ─► waiting ──► attempt ──┤
                   ▲                 └─ failed or partial ─► waiting again (30 min, 1 h, 2 h, 4 h later)
                   │                                          after the last retry:
                   │                                            failed  ─► gave_up (alert, marked partial)
                   │                                            partial ─► done (keeps what it loaded)
                   └── reset (by hand)
first seen ─► skipped   (not loaded on purpose; the reason is in last_status)
```

| State | Means | Reason (`last_status`) |
| --- | --- | --- |
| `waiting` | An attempt is planned at `next_attempt_at`. | - |
| `done` | Loaded. Also used for sessions that were already in the database (a backfill or a manual load). | `ok` or `partial` |
| `gave_up` | Every attempt failed. You got one alert; the session is marked partial. | `failed` |
| `skipped` | Not loaded, on purpose. | `missed`, `not_scheduled` or `cancelled` |

The three skip reasons:

- **`missed`: it was already history when the scheduler first saw it.** The schedule is for
  sessions as they happen. A session that had ended more than 3 days before the scheduler first
  saw it is not loaded automatically: loading past seasons is what the backfill
  (`pitwall-ingest backfill`, PW-10) is for, done on purpose. Without this rule, the very first
  tick would treat the whole season as "just finished" and load every session you had not
  loaded yet, for hours. A session the scheduler knew about **before** it ended is never
  missed: if your laptop was off for a week, it loads when the laptop is back on.
- **`not_scheduled`: its type is not in the list.** By default Race, Qualifying, Sprint and
  Sprint Qualifying are loaded; practice and pre-season testing are not (they are large and
  nothing in Pit Wall uses them yet). Change the list with `SCHEDULE_SESSIONS`; sessions skipped
  this way are planned again when their type is added (unless they are history by then).
- **`cancelled`**: the calendar marks it cancelled.

`reset` puts any session back to `waiting`, due at the next tick, whatever its state.

## The timing rules

| Rule | Default | Setting |
| --- | --- | --- |
| First attempt | 2 hours after the session ends (OpenF1 needs time to finish the data) | `SCHEDULE_FIRST_DELAY_MINUTES` |
| Retries, when a load failed or loaded partial data | after 30 min, 1 h, 2 h, 4 h | `SCHEDULE_RETRY_MINUTES` |
| Session types loaded | Race, Qualifying, Sprint, Sprint Qualifying | `SCHEDULE_SESSIONS` |
| Older than this when first seen: skipped as history | 72 hours | `SCHEDULE_CATCH_UP_HOURS` |
| Loads per tick | 3 (a backlog drains over a few ticks) | `SCHEDULE_LOADS_PER_TICK` |

Retries count attempts, not hours: a laptop asleep during the retry window makes its attempts
when it wakes up. Two ticks never run at the same time (a Postgres lock), so n8n and the CLI
can never load the same session twice at once.

## Which database is which

Since PW-28 the stack, this service included, runs from the hub
([agent-avenger/deploy](https://github.com/Dawoodikram482/agent-avenger/tree/main/deploy)), on your PC and on the always-on VM, and its own Postgres
is Pit Wall's database:

| Who | Reads | Points at |
| --- | --- | --- |
| The service in the stack (what n8n calls) | the hub's `deploy/.env` (`POSTGRES_PASSWORD`) | the stack's Postgres, **owner** login; it migrates the schema when it starts |
| `uv run pitwall-ingest ...` in your terminal | `DATABASE_URL` in this repo's `.env` | the stack's Postgres on `localhost:5432`; `load`, `backfill`, `schedule tick` and `schedule reset` need the owner login |
| The MCP server and ask_sql, in the stack | set by the hub's compose file | the same Postgres, **`pitwall_reader`** (read-only) |
| The public demo | Secret Manager | **Neon**: a read-only copy of the VM's database, replaced every night |

Nothing loads into Neon any more: the VM copies its database there every night
(`deploy/bin/neon-sync.sh` in the hub), so anything written to Neon directly is gone the next
morning.

## Start it

On your PC, from the hub's `deploy` folder (its README has the details, including moving
your data from the old stack that used to live here):

```powershell
cd "C:\Agent Avengers\agent-avenger\deploy"
copy .env.example .env     # then fill it in
docker compose -f compose.yaml -f compose.dev.yaml up -d --build
```

| Setting in the hub's `deploy/.env` | What it is |
| --- | --- |
| `INGEST_API_TOKEN` | Any long random string; n8n and the UI send it to the service. |
| `PITWALL_ALERT_URL` | Your ntfy topic, e.g. `https://ntfy.sh/pitwall-<something-unguessable>`. Install the ntfy app and subscribe to the same topic. Empty: no alerts. |

Open n8n at <http://localhost:5678> (create the local owner account the first time; on the
VM it is `https://pitwall.<tailnet>.ts.net:8443`). The two workflows, *Pit Wall: post-session
loads* and *Pit Wall: race debrief*, are imported and published. Each tick is one execution
under *Executions*.

The workflows live in the hub, in `deploy/n8n/workflows/`, and n8n imports them every time it
starts: edit them there, not only in the n8n editor, then `docker compose restart n8n` (the
VM restarts it by itself when they change). To keep a change made in the editor, export it
(*... > Download*) over the file in the hub.

To pause the automatic loads: `docker compose stop n8n`. To resume: `docker compose start n8n`
(both in the hub's `deploy` folder).

## What you will see right now

The 2026 season is over and its sessions ended weeks ago, so after the first tick:

- every Race, Qualifying and Sprint you already loaded with the backfill is `done`;
- the rest of the 2026 sessions are `skipped` / `missed` (history: use the backfill for them);
- practice and testing are `skipped` / `not_scheduled`;
- nothing is `waiting`, so ticks do nothing until the 2027 calendar appears. The 2027 races
  will then be `waiting` from the moment they are in the calendar, and load after each one.

```bash
uv run pitwall-ingest schedule show --year 2026     # the table, with a "why" column
```

If you ran 0.7.0 (the first version of this story), it had already planned the past sessions
as due and may have loaded some of them since. Migration 0003, applied when the service
starts, turns every waiting past or practice session into `skipped`, including ones 0.7.0
had started retrying, so they stop and cannot send alerts. What 0.7.0 already loaded stays
loaded (`done`).

## Look and act

```powershell
Invoke-RestMethod "http://localhost:8000/schedule?year=2026" | Select-Object -ExpandProperty sessions |
  Format-Table session_key, meeting_name, session_name, state, last_status, attempts, next_attempt_at
uv run pitwall-ingest schedule show --year 2026           # the same, as a table
uv run pitwall-ingest schedule tick                       # one tick by hand, without n8n (writes)
uv run pitwall-ingest schedule reset --session-key 11396  # load again at the next tick (writes)
```

(In PowerShell, `curl` is `Invoke-WebRequest`; use `curl.exe` for the real curl.)

## Demo: replay a race night

Nothing is due today, so to see the whole chain work, pretend it is a past race night. The CLI
always accepts `--now`; the HTTP endpoint only with `SCHEDULE_ALLOW_CLOCK_OVERRIDE=true`.

```bash
uv run pitwall-ingest schedule show --year 2026                  # find the Mexico City GP race's key
uv run pitwall-ingest schedule reset --session-key <race key>    # waiting, due now
uv run pitwall-ingest schedule tick --now 2026-11-02T02:00:00Z   # loads it and lists the debrief
```

To see n8n send the debrief and an alert, send the tick through the service instead (with
`SCHEDULE_ALLOW_CLOCK_OVERRIDE=true` set and the stack restarted):
`curl.exe -X POST localhost:8000/schedule/tick -H "Authorization: Bearer <token>" -H "Content-Type: application/json" -d "{\"now\": \"2026-11-02T02:00:00Z\"}"`,
or just test your phone with `curl.exe -d "test" <PITWALL_ALERT_URL>`.

## How it was checked

- The rules are tested case by case: first attempt, retries, give up, partial kept, history
  skipped on first sight but never once known, session types in and out of the list, reset.
- The scheduler with the recorded Singapore weekend, the store and a full tick on Postgres,
  the API and the CLI; migration 0003's clean-up on sample rows.
- Both workflows ran in n8n 2.49.9: n8n drove the real service, which loaded from a stand-in
  OpenF1 into Postgres; a race reached the debrief webhook, a session given up became one ntfy
  message, and with the service stopped exactly one outage alert was sent over several ticks.
