# 6. Idempotent session loads; quality problems make a run partial, not a failure

- **Status:** Accepted
- **Date:** 2026-12-14

## Context

PW-7 loads a session from OpenF1 into Postgres with one command. Loads will be repeated:
after a failure, when OpenF1 corrects data, when a derivation changes, and on every
scheduled run. OpenF1's data is also imperfect (the PW-4 spike and PW-6 found retirement
laps without times, and a 2023 race with stints but no pit stops).

## Decision

- **Upsert on natural keys.** Every table is written with `INSERT ... ON CONFLICT DO UPDATE`
  on its natural key (session, driver, lap and so on; race control on time and text), so
  loading a session again updates rows instead of duplicating them. The derived
  `safety_car_periods` are replaced per session instead, so a period that disappears from
  the source disappears from the database.
- **One transaction per session.** Either all of a session's rows are written or none.
- **Quality checks warn, they do not stop the load.** Missing laps against the
  classification, completed laps outside any stint, stints without pit stops, impossible lap
  times, a missing grid or classification: each becomes a warning on the run, and the run is
  `partial`. Values the database would reject (zero or negative lap times) are cleared first.
- **Every attempt is logged** in `ingestion_runs` (status, requests, rows written, warnings,
  error, start and end time) and the session's `load_status` follows the latest run.
- **The HTTP trigger is asynchronous.** `POST /sessions/{key}/load` opens a run, returns 202
  with the run's URL straight away and loads in the background; the caller polls
  `GET /ingestion-runs/{id}`. It is protected by a bearer token when `INGEST_API_TOKEN` is set.

## Alternatives considered

- **Delete and re-insert every table per session:** also idempotent and simpler, but every
  reload churns every row, and a failed load between delete and insert would lose data
  without a transaction around both.
- **Fail the load on any quality problem:** the data would never load for races where
  OpenF1 is incomplete, which are exactly the ones worth seeing flagged.
- **A synchronous HTTP endpoint:** a full race takes seconds to a minute under the rate
  limit, longer than a client should hold a request open.

## Consequences

- Reloading is always safe, so the scheduler (n8n, later) can simply retry.
- Rows removed from the source (other than derived tables) stay in the database until a
  cleanup is added; OpenF1 has not been seen to remove rows.
- A `partial` run needs a human to read its warnings; the run log makes them easy to find.
