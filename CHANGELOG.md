# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Changed

- The stack moved to the hub (PW-28): `agent-avenger/deploy` now runs this service with n8n,
  the MCP server, the agent, ask_sql and the UI, from released images on the always-on VM
  and from your clones on a PC. The n8n workflows moved with it.
- `compose.yaml` here is only a Postgres for development (`poe db-up`), now on
  `localhost:5433` as its own project, so it never touches the stack's database.

### Removed

- The full compose stack, `n8n/workflows/` and their tests (they live in the hub now, where
  n8n also imports its workflows before it starts: the fix for new webhooks answering 404).

## [0.11.1] - 2026-12-31

### Added

- The release now also builds the Docker image for linux/amd64 and linux/arm64 and pushes
  it to GitHub Container Registry as `ghcr.io/dawoodikram482/pitwall-ingest:<version>`
  (also `<major>.<minor>` and `latest`), for the always-on stack on the Oracle Ampere VM
  (PW-28).
- The published 2026 debriefs (PW-30): United States, Mexico City, São Paulo, Las Vegas and
  Qatar, reviewed and approved, in `docs/debriefs/2026/` with their index. Abu Dhabi's
  failed and is listed as not published yet.

## [0.11.0] - 2026-12-31

### Added

- `pitwall-ingest debrief request --year 2026 --from "United States"` (PW-30): asks n8n's
  *race debrief* workflow for each finished race of a season, one at a time, waiting for each
  to be written or failed. Races with a draft or an approved debrief are skipped (`--force`
  writes them again); a failure that says the models are rate limited stops the run, and the
  same command carries on later. Settings `DEBRIEF_WEBHOOK_URL`, `DEBRIEF_WAIT_MINUTES`.
- `pitwall-ingest debrief export --year 2026 --out docs/debriefs/2026`: the approved
  debriefs as Markdown files with their review record (who approved, when, edited or not)
  and an index. `--drafts` to preview.

## [0.10.0] - 2026-12-30

### Added

- Debrief review (PW-20): a fourth state, `approved`, locked until reopened.
  `PUT /debriefs/{key}/text` edits a draft, `POST /debriefs/{key}/approve` approves its
  current text with who and when, `POST /debriefs/{key}/reopen` makes it a draft again; a
  step that does not fit the state is 409 with the reason.
- The agent's own text is kept as `agent_markdown` next to the current `markdown`, with
  `edited` and `edited_at`: the grounding check covers the agent's text, not a person's
  edits. A rewrite (`force`) starts the review over.
- Migration 0005: the review columns and the new state; existing drafts keep their text as
  the agent's own. The downgrade turns approved debriefs back into drafts.
- The compose stack runs the web UI (`ui`, built from `../pitwall-ui`) on
  http://localhost:7860, wired to the agent, the MCP server and this service, with
  `INGEST_API_TOKEN` and `PITWALL_REVIEWER`.

### Changed

- A late failure keeps an approved debrief as it keeps a draft.

## [0.9.1] - 2026-12-30

### Fixed

- The `llm` service's image: llama.cpp publishes server images from a daily build, not
  for every release, so `server-b13805` did not exist. The default is now its CPU server
  tag, `ghcr.io/ggml-org/llama.cpp:server`, and `LLM_IMAGE` pins a tested digest.

## [0.9.0] - 2026-12-29

### Added

- The compose stack runs `ask_sql`'s back end (PW-26): `sql`, pitwall-sql's text-to-SQL
  service built from `../pitwall-sql` and reading its own `.env`, and `llm`, llama.cpp's
  server (pinned `server-b13805`) running the fine-tuned model as a `Q4_K_M` GGUF from
  `PITWALL_GGUF_REPO`, cached in the `llm-models` volume, with one slot so the schema
  prompt stays in its prompt cache. Both listen on localhost only (8090 and 8081).
- The MCP server gets `PITWALL_SQL_URL=http://sql:8000`; `ASK_API_TOKEN` is passed to the
  service and the MCP server alike.
- Settings `PITWALL_GGUF_REPO`, `PITWALL_HF_TOKEN` (read access), `ASK_API_TOKEN`,
  `LLM_THREADS`, `LLM_PORT` and `SQL_PORT`, and tests for the wiring.

## [0.8.1] - 2026-12-25

### Changed

- The MCP server in the compose stack reads its read-only `DATABASE_URL` from its own
  `../pitwall-mcp/.env`, as it does outside Docker, instead of a new
  `PITWALL_READER_DATABASE_URL` in this repo's `.env` (removed). Compose sets `HOST=0.0.0.0`
  in the container, since that `.env` says `127.0.0.1` and the agent could not reach it.
- `AGENT_PORT` is documented for when port 8080 is taken on your machine (by Apache, say).

## [0.8.0] - 2026-12-24

### Added

- Race debriefs (PW-19): the `debriefs` table (migration 0004), one row per race in the state
  `writing`, `draft` or `failed`, with the Markdown, the grounding result and how it was
  written. Endpoints `POST /debriefs` (claim; one writer per race, `?force=true` to write
  again), `PUT /debriefs/{key}` (store the draft), `POST /debriefs/{key}/failed`, and
  `GET /debriefs`, `GET /debriefs/{key}`, `GET /debriefs/{key}/markdown`.
- `pitwall-ingest debrief list|show`.
- The n8n workflow *Pit Wall: race debrief* (replaces the stub): claim, have the agent write
  it (`race.debrief`), save the draft, and send "debrief ready" or "no debrief" to ntfy.
- The compose stack runs the MCP server and the agent, built from `../pitwall-mcp` and
  `../pitwall-agent`, each reading its own `.env` (the MCP server its read-only
  `DATABASE_URL`, the agent its model keys); settings `PITWALL_AGENT_URL`, `AGENT_PORT`.
- `docs/debriefs.md` and ADR 8.

### Removed

- The debrief stub workflow (`n8n/workflows/pitwall-debrief-stub.json`); the race debrief
  workflow keeps its id and webhook path, so `PITWALL_DEBRIEF_URL` is unchanged.

## [0.7.1] - 2026-12-23

### Fixed

- The first scheduler tick no longer loads a whole past season. Sessions that had ended more
  than 3 days before the scheduler first saw them are `skipped` as `missed` (history is the
  backfill's job); a session known before it ended still loads however late the tick.
- The tests no longer read your `.env` or shell settings: with `INGEST_API_TOKEN` set
  (as the n8n stack needs), two API tests got 401 on your machine but not in CI.
- Practice and testing are no longer loaded automatically: `SCHEDULE_SESSIONS` (default
  Race, Qualifying, Sprint, Sprint Qualifying) chooses the session types; the others are
  `skipped` as `not_scheduled`.

### Added

- The `skipped` state, with the reason in `last_status` (`missed`, `not_scheduled`,
  `cancelled`). Migration 0003 adds it and skips what 0.7.0 planned by mistake: waiting
  practice and testing, and waiting sessions that ended more than 3 days ago, even if 0.7.0
  had started retrying them (so they cannot raise alerts). Settings `SCHEDULE_SESSIONS` and `SCHEDULE_CATCH_UP_HOURS`.
- `schedule show` has a "why" column, totals per state and a line explaining skipped rows.
- `docs/automation.md` rewritten: a session's life, why sessions are skipped, which database
  each part uses (owner versus reader login), what to expect in the off-season.

## [0.7.0] - 2026-12-22

### Added

- Automatic post-session loads (PW-9): `POST /schedule/tick` refreshes the race calendar
  (`season_sessions`, one request per season), loads every session 2 hours after it ends,
  retries failed or partial loads after 30 minutes, 1, 2 and 4 hours, then gives up and marks
  the session partial. The reply lists each attempt, the sessions given up (`alerts`) and the
  races ready for a debrief (`debriefs`). One tick at a time (Postgres advisory lock).
- `GET /schedule?year=` (the calendar with each session's load state) and
  `POST /schedule/{key}/reset`; CLI `pitwall-ingest schedule tick|show|reset`.
- `scheduled_loads` table (migration 0002).
- The compose stack runs the service and n8n 2.49.9 too; two versioned workflows in
  `n8n/workflows/` (post-session loads with ntfy alerts, and a debrief stub until PW-19) are
  imported and published on every start.
- Settings `SCHEDULE_FIRST_DELAY_MINUTES`, `SCHEDULE_RETRY_MINUTES`, `SCHEDULE_LOADS_PER_TICK`,
  `SCHEDULE_ALLOW_CLOCK_OVERRIDE`; `docs/automation.md`; ADR 7.

### Changed

- `INGEST_API_TOKEN` now protects every POST endpoint.
- CI checks that the compose file is valid and that the image carries migration 0002.

## [0.6.0] - 2026-12-14

### Added

- `pitwall-ingest backfill --from YEAR --to YEAR [--sessions ...] [--reload]` (PW-10): loads every
  finished session of a range of seasons in date order; resumable (skips loaded and partial
  sessions, retries failed ones); progress and ETA logged after every session; summary of
  loaded, partial, failed, skipped and not-finished sessions; exit code 1 on failures.
- A run left `running` by an interruption is closed as `failed` ("abandoned") when its session
  is loaded again.
- Quality check: stints that end before they start (found in three 2026 races) are dropped with
  a warning instead of failing the whole session.

### Changed

- The OpenF1 client remembers meeting details and finished weekends' session lists, saving
  two requests per session during a backfill.
- Exact duplicate rows are dropped silently; only rows that share a key but differ raise a warning.
- Errors on a run are cut to their first line (at most 300 characters); database errors used to
  include the whole SQL statement.

## [0.5.0] - 2026-12-14

### Added

- Built on agent-core (pinned to v0.2.1): settings extend `AgentSettings`, the CLI starts with
  agent-core's `bootstrap` (fail-fast settings, structured logging, optional Langfuse tracing).
- Every log line of a load carries `run_id`, `session_key` and `correlation_id`.
- HTTP requests get a correlation id, echoed in the `X-Request-ID` response header.

### Changed

- Logging moved from the standard library to agent-core's structlog setup.
- The Docker build stage installs git to fetch agent-core.

## [0.4.0] - 2026-12-14

### Added

- Session loader (PW-7): `pitwall-ingest load --session-key K` or `--meeting-key K` (a whole
  weekend), and `POST /sessions/{key}/load` with `GET /ingestion-runs/{id}` to poll the run.
- Derived lap columns (pit-in lap, stint, tyre age, position, gap to leader, laps down,
  interval at the end of each lap) and safety car periods from race control.
- Idempotent writes: upserts on natural keys in one transaction per session.
- Data-quality checks; problems mark the run `partial` with warnings instead of failing.
- Every load recorded in `ingestion_runs`; `sessions.load_status` follows the latest run.
- Optional bearer token for the load endpoint (`INGEST_API_TOKEN`).
- Database tests start their own Postgres with Testcontainers when Docker is available.
- ADR 6: idempotent loads and partial runs.

### Changed

- `pitwall-ingest` is now a command with `serve` (default) and `load`.

## [0.3.0] - 2026-12-14

### Added

- OpenF1 client (PW-6): async, typed (one Pydantic model per endpoint), with a sliding-window
  rate limiter (2/s and 28/min by default), retries with backoff and jitter on timeouts, 5xx
  and 429 (honouring `Retry-After`), 404 treated as no rows, and an on-disk cache of finished
  sessions.
- `F1DataSource` port, so another data source can sit behind the same interface.
- `OPENF1_*` settings; `examples/fetch_race.py` to check the client against the live API.
- Recorded OpenF1 fixtures from the 2026 Singapore Grand Prix; tests make no live calls.

## [0.2.0] - 2026-11-24

### Added

- Database schema (PW-5): SQLAlchemy 2.0 models for meetings, sessions, session drivers, laps,
  stints, pit stops, race control, safety car periods, weather, results, starting grid and
  ingestion runs, with OpenF1's natural keys as primary keys.
- Alembic with the initial migration; `poe migrate` and `poe migration` tasks.
- `compose.yaml` with Postgres 16, a named volume and a health check; `poe db-up` and `poe db-down`.
- `DATABASE_URL` setting (pydantic-settings) and an engine helper.
- CI job that applies the migrations to a fresh Postgres, runs `alembic check`, downgrades and
  upgrades again, and runs the constraint tests.
- Migrations are included in the Docker image.
- ADR 5: SQLAlchemy 2.0 and Alembic, checked in CI.

## [0.1.0] - 2026-11-22

### Added

- Project created from python-service-template: layered package with a `/health` endpoint,
  uv, ruff, mypy strict, pytest with an 80% coverage gate, pre-commit hooks, Dockerfile and CI.
- Release workflow: merging a new version to main tags it and publishes release notes from this file.
- OpenF1 data spike (PW-4): `notebooks/01-openf1-spike.ipynb`, findings in `docs/spike-openf1.md`,
  ADR 3 (OpenF1 is the session data source) and ADR 4 (store lap-level data).
- nbstripout pre-commit hook, so notebook outputs never reach git.
