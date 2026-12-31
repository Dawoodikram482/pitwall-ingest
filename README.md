# pitwall-ingest

[![CI](https://github.com/Dawoodikram482/pitwall-ingest/actions/workflows/ci.yml/badge.svg)](https://github.com/Dawoodikram482/pitwall-ingest/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![mypy strict](https://img.shields.io/badge/mypy-strict-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

The ingestion service of [Pit Wall](https://github.com/Dawoodikram482/agent-avenger), an AI race
strategist for Formula 1. It loads session data (laps, stints, pit stops, weather, race
control, results) from the free [OpenF1](https://openf1.org) API into Postgres, where the
rest of Pit Wall reads it.

## Status

| Story | What | State |
| --- | --- | --- |
| PW-4 | Data spike: what OpenF1 really returns, request budget, source decision, draft schema | Done: [findings](docs/spike-openf1.md) |
| PW-5 | Database schema: SQLAlchemy models, Alembic migrations, local Postgres, CI checks | Done |
| PW-6 | OpenF1 client: typed, rate-limited, retrying, cached | Done |
| PW-7 | Load a session or a whole weekend with one command; idempotent; quality checks; run log | Done |
| PW-10 | Backfill whole seasons: resumable, rate-limited, progress with ETA, summary report | Done |
| PW-9 | Automatic post-session loads with n8n: calendar-driven, retries, alerts, debrief webhook | Done |
| PW-19 | Race debriefs: written by the agent after each race, stored here as drafts, one per race | Done |
| PW-26 | The compose stack runs `ask_sql`'s text-to-SQL service and the fine-tuned model (llama.cpp) | Done |
| PW-20 | Debrief review (edit, approve, reopen; the agent's text kept) and the web UI in the stack | Done |

## Data sources

| Source | Used for | Notes |
| --- | --- | --- |
| [OpenF1](https://openf1.org) | Every session from 2023: laps, stints, pit stops, weather, race control, positions, gaps, results | Free, no key; 3 requests/s and 30/min ([ADR 3](docs/adr/0003-openf1-is-the-session-data-source.md)) |
| [Jolpica](https://github.com/jolpica/jolpica-f1) (Ergast successor) | Season calendar; results before 2023 | Free, no key |

FastF1 is not used: loading timing data now needs a personal F1 account (see the spike).

## Quickstart

Requires [uv](https://docs.astral.sh/uv/getting-started/installation/). uv installs Python 3.12 itself if needed.

```bash
uv sync              # create .venv with all dependencies
uv run poe check     # lint, type check and tests
uv run poe run       # start the service on http://127.0.0.1:8000
```

Then open <http://127.0.0.1:8000/health> or the API docs at <http://127.0.0.1:8000/docs>.

With Docker:

```bash
docker build -t pitwall-ingest .
docker run --rm -p 8000:8000 pitwall-ingest
```

## Loading sessions

```bash
uv run poe db-up && uv run poe migrate        # once: Postgres with the latest schema
uv run pitwall-ingest load --session-key 11396   # one session (2026 United States GP race)
uv run pitwall-ingest load --meeting-key 1297    # every session of that weekend
```

Each load prints one line per session, for example
`session 11396 (Race): OK - 1654 rows, 13 requests, 53.0 s, run 7`, plus any warnings.
The whole 2026 Austin weekend (5 sessions) takes about 2 minutes: 57 requests, paced by the
rate limiter at 28 per minute.

What a load does ([ADR 6](docs/adr/0006-idempotent-loads-and-partial-runs.md)):

1. Fetches the session, its weekend, and every endpoint; for a race or sprint also the
   starting grid from the matching qualifying session.
2. Builds the rows, including the derived lap columns (pit-in lap, stint, tyre age,
   position and gaps at the end of each lap) and safety car periods.
3. Runs the quality checks: laps against the classification, laps outside any stint,
   stints without pit stops, impossible lap times, missing grid or results.
4. Upserts everything in one transaction, so loading again changes nothing.
5. Records the run in `ingestion_runs`: `ok`, `partial` (loaded, with warnings) or `failed`
   (nothing written, error recorded). `load` exits with 1 if any session failed.

Over HTTP (`uv run pitwall-ingest serve`):

```bash
curl -X POST localhost:8000/sessions/11396/load -H "Authorization: Bearer $INGEST_API_TOKEN"
# 202 {"run_id": 8, "session_key": 11396, "status": "running", "run_url": "/ingestion-runs/8"}
curl localhost:8000/ingestion-runs/8
```

Set `INGEST_API_TOKEN` anywhere the service is reachable by others; without it the load
endpoint is open (fine on your own machine only).

## Backfilling seasons

```bash
uv run pitwall-ingest backfill --from 2023 --to 2026                          # every finished session
uv run pitwall-ingest backfill --from 2023 --to 2026 --sessions "Race,Sprint,Qualifying"
```

- **Resumable:** sessions already `loaded` or `partial` are skipped, so after an interruption
  (Ctrl+C, a closed laptop, a network drop) the same command carries on where it stopped.
  `failed` sessions are tried again; `--reload` loads everything again. A run left `running` by
  an interruption is closed as `failed` ("abandoned") when its session is loaded again.
- **Paced by the client:** 28 requests a minute and 11 to 13 requests per session, so about
  25 seconds per session. Progress and an ETA are logged after every session.
- **Sessions that have not finished** (or ended less than 30 minutes ago) are left for a later
  run; future and cancelled meetings are ignored.
- **Summary:** sessions loaded (ok, partial, failed), skipped and not finished, plus every
  failure with its error. Exit code 1 if any session failed.

How long it takes, from a cold cache: every session of 2023 to 2026 (about 480) is roughly
3 to 4 hours, so run it overnight; races, sprints and qualifying only (about 200) take about
1.5 hours. The 2026 races alone took about 10 minutes. The data fits comfortably in a free
Postgres plan (well under 0.5 GB).

Results before 2023 (Jolpica) were left out of this story: OpenF1 starts in 2023, and the
strategy tools need laps and stints, which older seasons do not have.

## Automatic loads (n8n)

`docker compose up -d --build` starts Postgres, this service and [n8n](https://n8n.io). Every
15 minutes n8n calls `POST /schedule/tick`: the service refreshes the race calendar, loads
each race, qualifying and sprint 2 hours after it ends, retries after 30 minutes, 1, 2 and 4
hours when the data is missing or incomplete, and then gives up. It is for sessions as they
happen: past seasons stay the backfill's job, and practice is skipped unless you add it. n8n sends a phone notification (an
[ntfy](https://ntfy.sh) topic) for every session given up, and a debrief request after each
race. The schedule is in Postgres, so a laptop that slept through a race night catches up
when it wakes. Details, settings and a replay of a past race night: [docs/automation.md](docs/automation.md).

```bash
curl http://localhost:8000/schedule?year=2026     # the calendar with each session's state
uv run pitwall-ingest schedule tick               # one tick by hand (--now for a replay)
uv run pitwall-ingest schedule reset --session-key 11396
```

## Race debriefs

After each race n8n has the agent ([pitwall-agent](https://github.com/Dawoodikram482/pitwall-agent),
skill `race.debrief`) write a short Markdown report: result, tyre strategies, safety cars and
red flags, pace, with every number checked against the data. This service keeps it as a
draft in the `debriefs` table, one per race: n8n claims the race first (`POST /debriefs`),
so a repeated request never writes it twice. The compose stack runs the agent and the MCP
server too, built from their clones next to this one and reading their own `.env` files. Details and a replay of the 2026 Qatar
Grand Prix: [docs/debriefs.md](docs/debriefs.md).

A person then reviews each draft (PW-20): edit it, approve it (locked, with who and when)
or reopen it, in the web UI's *Debriefs* tab or through `PUT /debriefs/{key}/text`,
`POST /debriefs/{key}/approve` and `POST /debriefs/{key}/reopen`. The agent's own text is
kept next to any edit, and an edited debrief says the grounding check does not cover the
edits. The web UI ([pitwall-ui](https://github.com/Dawoodikram482/pitwall-ui)) runs in the
stack on http://localhost:7860.

### `ask_sql` in the stack (PW-26)

The stack also runs the MCP tool `ask_sql`'s back end: `sql` (pitwall-sql's `POST /ask`,
built from `../pitwall-sql` and reading its `.env`: the read-only `DATABASE_URL` and
`GROQ_API_KEY`) and `llm`, llama.cpp's server running the fine-tuned model as a 4-bit
GGUF on the CPU (about 1.5 GB of memory). Set `PITWALL_GGUF_REPO` and a read-only
`PITWALL_HF_TOKEN` in `.env`; the first start downloads the model (about 1 GB) into the
`llm-models` volume, and Groq answers until it is up. The MCP server is wired to `sql`, and
`ASK_API_TOKEN` (optional) is passed to both. How it works and how to measure it:
[pitwall-sql docs/serving.md](https://github.com/Dawoodikram482/pitwall-sql/blob/main/docs/serving.md).

```bash
curl -s localhost:8090/ask -H 'content-type: application/json' -d '{"question": "Who won Monaco 2025?"}'
docker compose logs -f llm                       # the model download and the server
```

```bash
uv run pitwall-ingest debrief list --year 2026
uv run pitwall-ingest debrief show --session-key <race key>      # the Markdown
curl http://localhost:8000/debriefs/<race key>/markdown
uv run pitwall-ingest debrief request --year 2026 --from "United States"   # past races, one at a time
uv run pitwall-ingest debrief export --year 2026 --out docs/debriefs/2026  # the approved ones as Markdown
```

The published debriefs: [docs/debriefs/2026](docs/debriefs/2026/README.md).

Debriefs for races that finished before the automation ran (the end of 2026) are asked for
with `debrief request`: [docs/debriefs.md](docs/debriefs.md#debriefs-for-past-races-pw-30).

## Logging and settings

The service is built on [agent-core](https://github.com/Dawoodikram482/agent-core), pinned to a
release in `pyproject.toml`. It provides:

- **Settings:** `Settings` extends agent-core's `AgentSettings`, so `SERVICE_NAME`, `ENVIRONMENT`,
  `LOG_LEVEL`, `LOG_FORMAT` and the `LANGFUSE_*` keys work alongside this service's own.
  Invalid settings stop the command with a readable message (exit code 2).
- **Structured logs:** readable console lines in development, JSON everywhere else. Every line
  written during a load, including the HTTP client's, carries `run_id`, `session_key` and
  `correlation_id` (`load-<run id>`), so one load can be followed from start to end.
- **Request ids:** every HTTP request gets a correlation id, taken from `X-Request-ID` when the
  caller sends one, and returned in the response's `X-Request-ID` header.

```json
{"event": "session load finished", "status": "ok", "rows": 1697, "requests": 3, "run_id": 2,
 "session_key": 11388, "correlation_id": "load-2", "service": "pitwall-ingest", "env": "production"}
```

## OpenF1 client

`OpenF1Client` (`adapters/openf1/`) is the service's only way to reach OpenF1. It implements
the `F1DataSource` port (`domain/ports.py`), so another source could be added behind the same
interface later (ADR 3).

```python
from pitwall_ingest.adapters.openf1 import OpenF1Client
from pitwall_ingest.config import get_settings

async with OpenF1Client.from_settings(get_settings()) as openf1:
    sessions = await openf1.sessions(meeting_key=1296)
    laps = await openf1.laps(session_key=11388)  # list[Lap], typed and validated
```

| Situation | What the client does |
| --- | --- |
| Every request | Waits for a sliding-window limiter: 2/s and 28/min by default, under the free tier's 3/s and 30/min |
| HTTP 404 | OpenF1's way of saying "no rows": returns an empty list |
| Timeout, connection error, HTTP 5xx, body that is not JSON | Retries with exponential backoff and full jitter (4 attempts by default) |
| HTTP 429 | Retries after the `Retry-After` header, or with backoff when it is missing |
| Any other 4xx | Raises `OpenF1RequestError` at once |
| Rows that do not match the models | Raises `OpenF1ResponseError` |
| Session finished more than 30 minutes ago | Caches the response on disk (`.cache/openf1`) forever; a re-run sends no request |

Try it against the live API (not run in CI): `uv run python examples/fetch_race.py 2026 Singapore`.
The first run sends 13 requests (about 7 s); a second run is served from the cache.

## Database

Postgres 16. The tables follow the spike's schema ([section 6](docs/spike-openf1.md#6-draft-schema)):
`meetings`, `sessions`, `session_drivers`, `laps`, `stints`, `pit_stops`, `race_control`,
`safety_car_periods`, `weather`, `session_results`, `starting_grid` and `ingestion_runs`.
Primary keys are OpenF1's natural keys, so reloading a session updates rows instead of
duplicating them.

```bash
cp .env.example .env          # DATABASE_URL already points at the compose database
uv run poe db-up              # Postgres in Docker, waits until healthy
uv run poe migrate            # alembic upgrade head
```

Changing the schema: edit `src/pitwall_ingest/adapters/db/models.py`, then
`uv run poe migration "what changed"`, review the generated file in `migrations/versions/`,
and run `uv run poe migrate`. CI fails if the models and migrations differ ([ADR 5](docs/adr/0005-sqlalchemy-and-alembic.md)).

The database tests (migrations and the end-to-end loader test) need a Postgres they can wipe.
With Docker running they start one themselves through Testcontainers, so plain
`uv run poe check` runs them. You can also point them at an **empty throwaway** database:

```bash
docker compose exec db createdb -U pitwall pitwall_test
TEST_DATABASE_URL=postgresql+psycopg://pitwall:pitwall@localhost:5432/pitwall_test uv run pytest -m postgres
```

Without Docker and without `TEST_DATABASE_URL` those tests are skipped.

## Notebooks

Spikes and data exploration live in `notebooks/`. Their packages are in a separate group,
so the service and CI do not install them:

```bash
uv sync --group notebook
uv run poe notebook      # opens Jupyter Lab; or open the .ipynb in VS Code
```

Outputs are stripped on every commit by the nbstripout pre-commit hook.

## Tasks

Run `uv run poe` to list them.

| Task | What it does |
| --- | --- |
| `uv run poe check` | Everything CI runs: lint, type check, tests |
| `uv run poe lint` | ruff lint and format check |
| `uv run poe format` | Fix lint issues and format the code |
| `uv run poe typecheck` | mypy --strict on `src`, `tests` and `scripts` |
| `uv run poe test` | pytest with coverage |
| `uv run poe run` | Start the service |
| `uv run poe dev` | Start with auto-reload |
| `uv run poe hooks` | Install the pre-commit hooks |
| `uv run poe db-up` / `db-down` | Start or stop the local Postgres |
| `uv run poe migrate` | Apply all migrations |
| `uv run poe migration "msg"` | Generate a migration from model changes |
| `uv run poe notebook` | Open the notebooks in Jupyter Lab |

## Project layout

```text
src/pitwall_ingest/
├── api/         HTTP routes: turn requests into service calls
├── services/    Use cases: orchestrate domain logic through ports
├── domain/      Business models and ports (interfaces); depends on nothing else
├── adapters/    Implementations of ports: databases, HTTP clients, clocks
└── __main__.py  Entry point: python -m pitwall_ingest
tests/           Unit and API tests
notebooks/       Spikes and data exploration (outputs stripped)
examples/        Live checks against real services (not run in CI)
migrations/      Alembic migrations (versions/0001_initial_schema.py, ...)
compose.yaml     The stack: Postgres, the service, n8n, the MCP server, the agent, ask_sql's service and model, the UI
n8n/workflows/   The n8n workflows (imported on every docker compose up)
docs/adr/        Architecture decision records
```

Dependencies point inward: `api → services → domain ← adapters`. Services depend on
ports, not on adapters, so tests swap in fakes (see `FakeClock` in `tests/conftest.py`).

## Configuration

Copy `.env.example` to `.env` and adjust. `.env` is git-ignored.

| Variable | Default | Meaning |
| --- | --- | --- |
| `HOST` | `127.0.0.1` (Docker: `0.0.0.0`) | Address the server binds to |
| `PORT` | `8000` | Port the server listens on |
| `INGEST_API_TOKEN` | - | Bearer token for every POST and PUT endpoint |
| `SCHEDULE_FIRST_DELAY_MINUTES` | `120` | First load attempt this long after a session ends |
| `SCHEDULE_RETRY_MINUTES` | `30,60,120,240` | Waits before each retry, then give up |
| `SCHEDULE_LOADS_PER_TICK` | `3` | Loads per scheduler tick |
| `SCHEDULE_SESSIONS` | `Race,Qualifying,Sprint,Sprint Qualifying` | Session names loaded automatically |
| `SCHEDULE_CATCH_UP_HOURS` | `72` | Sessions older than this when first seen are history: skipped |
| `SCHEDULE_ALLOW_CLOCK_OVERRIDE` | `false` | Let `POST /schedule/tick` take a `now` (demos) |

## Design decisions

- [ADR 1: Record architecture decisions](docs/adr/0001-record-architecture-decisions.md)
- [ADR 2: Use poethepoet as the task runner](docs/adr/0002-poethepoet-task-runner.md)
- [ADR 3: OpenF1 is the source of session data; Jolpica for the calendar; no FastF1](docs/adr/0003-openf1-is-the-session-data-source.md)
- [ADR 4: Store lap-level data; reduce time series to one value per lap](docs/adr/0004-store-lap-level-data.md)
- [ADR 5: SQLAlchemy 2.0 models and Alembic migrations, checked in CI](docs/adr/0005-sqlalchemy-and-alembic.md)
- [ADR 6: Idempotent session loads; quality problems make a run partial](docs/adr/0006-idempotent-loads-and-partial-runs.md)
- [ADR 7: Scheduling state lives in the service; n8n is the clock and the messenger](docs/adr/0007-scheduler-state-in-the-service-n8n-as-the-clock.md)
- [ADR 8: Debriefs are stored by the ingest service and written by the agent](docs/adr/0008-debriefs-stored-by-ingest-written-by-the-agent.md)

## License

[MIT](LICENSE)
