# 7. Scheduling state lives in the service; n8n is the clock and the messenger

> **Update (PW-28):** the compose stack and the n8n workflows moved to the hub,
> [agent-avenger/deploy](https://github.com/Dawoodikram482/agent-avenger/tree/main/deploy), which
> runs them from released images on an always-on VM. The decision stands; only where the stack
> lives changed.


- **Status:** Accepted
- **Date:** 2026-12-22

## Context

PW-9 loads every session automatically after it ends, retries for several hours when the
data is not ready, gives up with an alert, and asks for a debrief after each race. It runs
in Docker on a laptop (free), so it has to cope with the machine sleeping through a race
night. n8n is in the stack for the orchestration and messaging part of the project.

The retry logic could live in n8n (Wait nodes, loops and counters inside a long-running
execution) or in the ingest service.

## Decision

- **The service owns the schedule.** A `scheduled_loads` table holds, per calendar session,
  its state (`waiting`, `done`, `gave_up`), the attempts made and the time of the next one.
  The rules are pure functions (`domain/schedule.py`), unit-tested case by case.
- **n8n only keeps time and delivers messages.** Every 15 minutes it calls
  `POST /schedule/tick`; the service refreshes the calendar (two OpenF1 requests per
  season), makes the attempts that are due and replies with what happened. n8n sends an
  alert for each session given up and a debrief request for each race that finished loading.
- **Retries count attempts, not hours.** First attempt 2 hours after the session ends, then
  retries after 30 minutes, 1, 2 and 4 hours (configurable). A laptop that slept through
  the night makes its attempts when it wakes up instead of giving up on untried sessions.
- **Partial data is retried too**, since it usually means data was still arriving; after
  the last retry it is kept. A session that failed every time is given up: an alert goes
  out once and the session is marked `partial`.
- **One tick at a time**, enforced by a Postgres advisory lock, so n8n, the CLI and a second
  service instance can never load the same session twice at once.
- **Alerts go to an [ntfy](https://ntfy.sh) topic**: free, no account, push notifications on a
  phone. Any service that accepts a POST with the message as the body works. If the service
  itself does not answer, n8n alerts at most once every 6 hours.
- **New sessions only, and only the useful types** (added in 0.7.1). A session that had ended
  more than 3 days before the scheduler first saw it is skipped as `missed`: the first tick
  of 0.7.0 treated a whole past season as just finished and would have loaded every session
  not loaded yet, for hours. Past seasons stay the backfill's job, done on purpose. Practice
  and testing are skipped as `not_scheduled` unless `SCHEDULE_SESSIONS` adds them. A session
  known before it ended is never missed, so the laptop catch-up still holds.
- **The workflows are files in the repo**, imported and published by a one-shot container on
  every `docker compose up`, so the repo is their source of truth.

## Consequences

- The logic that matters is in Python, tested with fakes and on Postgres, and works the same
  from the CLI (`pitwall-ingest schedule tick`) without n8n.
- n8n's executions stay short and stateless; restarting n8n loses nothing.
- A tick loads at most three sessions, so a backlog after a long sleep drains over a few
  ticks rather than in one long request.
- The schedule only knows sessions the calendar lists; a session added late is picked up by
  the next tick's calendar refresh.
