"""Command line: ``pitwall-ingest serve`` and ``pitwall-ingest load``.

    pitwall-ingest load --session-key 11388     # one session
    pitwall-ingest load --meeting-key 1296      # every session of a race weekend
    pitwall-ingest backfill --from 2023 --to 2026 [--sessions Race,Qualifying] [--reload]
    pitwall-ingest schedule tick [--now 2026-11-01T22:00:00Z]   # what n8n runs every 15 min
    pitwall-ingest schedule show [--year 2026]
    pitwall-ingest schedule reset --session-key 11388           # load again at the next tick
    pitwall-ingest debrief list [--year 2026]                   # the race debriefs (PW-19)
    pitwall-ingest debrief show --session-key 11388             # one debrief's Markdown
    pitwall-ingest debrief request --year 2026 --from "United States"   # past races, one at a time
    pitwall-ingest debrief export --year 2026 --out docs/debriefs/2026  # approved ones as Markdown
    pitwall-ingest serve                        # HTTP API (also the default)

``load`` and ``backfill`` exit with 0 when every session loaded (ok or partial), 1 when any
failed, and 2
when the settings are invalid. Logs go to standard error (console in development, JSON
elsewhere; see ``LOG_FORMAT``), the summary to standard output.
"""

import argparse
import asyncio
import json
import os
import sys
import time
from collections.abc import Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from agent_core import SettingsError, bootstrap

from pitwall_ingest.config import Settings, get_settings
from pitwall_ingest.domain.debrief import Debrief, Status
from pitwall_ingest.domain.schedule import ScheduledLoad
from pitwall_ingest.services.backfill import BackfillReport
from pitwall_ingest.services.debrief_export import export
from pitwall_ingest.services.debrief_requests import DebriefRequester, Requested, finished_races
from pitwall_ingest.services.loader import LoadReport
from pitwall_ingest.services.schedule import TickReport
from pitwall_ingest.wiring import (
    BackfillerFactory,
    DebriefsFactory,
    LoaderFactory,
    SchedulerFactory,
    ScheduleStoreFactory,
    open_backfiller,
    open_debriefs,
    open_loader,
    open_schedule_store,
    open_scheduler,
)


def build_parser() -> argparse.ArgumentParser:
    """The argument parser, separate so tests can check it."""
    parser = argparse.ArgumentParser(prog="pitwall-ingest", description="Pit Wall ingest service")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("serve", help="run the HTTP API (default)")
    load = commands.add_parser("load", help="load a session or a race weekend into Postgres")
    target = load.add_mutually_exclusive_group(required=True)
    target.add_argument("--session-key", type=int, help="OpenF1 session key, e.g. 11388")
    target.add_argument("--meeting-key", type=int, help="OpenF1 meeting key: loads every session")
    load.add_argument("--json", action="store_true", help="print the reports as JSON")
    backfill = commands.add_parser(
        "backfill", help="load every finished session of a range of seasons (resumable)"
    )
    backfill.add_argument(
        "--from", dest="first_year", type=int, required=True, help="first season, e.g. 2023"
    )
    backfill.add_argument("--to", dest="last_year", type=int, required=True, help="last season, e.g. 2026")
    backfill.add_argument(
        "--sessions",
        type=lambda value: [name.strip() for name in value.split(",") if name.strip()],
        help='only these session names, e.g. "Race,Sprint,Qualifying" (default: all)',
    )
    backfill.add_argument("--reload", action="store_true", help="load sessions again even if already loaded")
    schedule = commands.add_parser("schedule", help="the automatic post-session loads (n8n runs tick)")
    actions = schedule.add_subparsers(dest="action", required=True)
    tick = actions.add_parser("tick", help="refresh the calendar and load the sessions that are due")
    tick.add_argument("--now", type=_utc_time, help="pretend it is this time, e.g. 2026-11-01T22:00:00Z")
    tick.add_argument("--json", action="store_true", help="print the report as JSON")
    show = actions.add_parser("show", help="the stored schedule of a season")
    show.add_argument("--year", type=int, help="default: this year")
    reset = actions.add_parser("reset", help="plan a session again from scratch, due at the next tick")
    reset.add_argument("--session-key", type=int, required=True)
    debrief = commands.add_parser("debrief", help="the race debriefs written after each race")
    debrief_actions = debrief.add_subparsers(dest="action", required=True)
    listing = debrief_actions.add_parser("list", help="one season's debriefs")
    listing.add_argument("--year", type=int, help="default: this year")
    shown = debrief_actions.add_parser("show", help="one debrief's Markdown")
    shown.add_argument("--session-key", type=int, required=True)
    request = debrief_actions.add_parser(
        "request", help="ask n8n's debrief workflow for past races, one at a time (PW-30)"
    )
    request.add_argument("--year", type=int, required=True)
    request.add_argument("--from", dest="first", help='first race, e.g. "United States" (default: the first)')
    request.add_argument("--to", dest="last", help='last race, e.g. "Abu Dhabi" (default: the last)')
    request.add_argument("--session-key", type=int, help="just this race")
    request.add_argument("--force", action="store_true", help="write again races that have a debrief")
    exported = debrief_actions.add_parser("export", help="write approved debriefs as Markdown files (PW-30)")
    exported.add_argument("--year", type=int, required=True)
    exported.add_argument("--out", type=Path, required=True, help="folder, e.g. docs/debriefs/2026")
    exported.add_argument("--drafts", action="store_true", help="include drafts too (to preview)")
    return parser


def _utc_time(value: str) -> datetime:
    """An ISO time; a time without a zone is taken as UTC."""
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


async def run_load(
    session_key: int | None, meeting_key: int | None, factory: LoaderFactory
) -> list[LoadReport]:
    """Run the load the arguments ask for."""
    async with factory() as loader:
        if session_key is not None:
            return [await loader.load_session(session_key)]
        assert meeting_key is not None  # noqa: S101 - argparse requires one of the two
        return await loader.load_meeting(meeting_key)


def format_report(report: LoadReport) -> str:
    """A short, human-readable summary of one load."""
    lines = [
        f"session {report.session_key} ({report.session_name or 'unknown'}): {report.status.upper()}"
        f" - {report.rows_written} rows, {report.requests} requests, {report.seconds} s, run {report.run_id}"
    ]
    lines += [f"  warning: {warning}" for warning in report.warnings]
    if report.error:
        lines.append(f"  error: {report.error}")
    return "\n".join(lines)


async def run_backfill(
    first_year: int,
    last_year: int,
    session_names: list[str] | None,
    reload: bool,
    factory: BackfillerFactory,
) -> BackfillReport:
    """Run the backfill the arguments ask for."""
    async with factory() as backfiller:
        return await backfiller.run(first_year, last_year, session_names=session_names, reload=reload)


def format_backfill(report: BackfillReport) -> str:
    """A short summary of a backfill, listing failures."""
    counts = report.counts
    minutes, seconds = divmod(int(report.seconds), 60)
    lines = [
        f"backfill {report.first_year}-{report.last_year}: {len(report.loads)} sessions loaded"
        f" ({counts['ok']} ok, {counts['partial']} partial, {counts['failed']} failed),"
        f" {report.plan.already_loaded} skipped (already loaded),"
        f" {report.plan.not_finished} not finished yet, {minutes}m{seconds:02d}s"
    ]
    lines += [f"  failed: session {load.session_key}: {load.error}" for load in report.failed]
    if counts["partial"]:
        lines.append("  partial loads have warnings: see ingestion_runs, or re-run load for details")
    return "\n".join(lines)


def _when(moment: datetime | None) -> str:
    return moment.strftime("%Y-%m-%d %H:%M UTC") if moment else "-"


def format_tick(report: TickReport) -> str:
    """A short summary of a scheduler tick."""
    if report.busy:
        return "another tick is running; nothing done"
    lines = [f"tick at {_when(report.now)}: calendar {report.calendar_sessions} sessions"]
    if report.calendar_error:
        lines.append(f"  calendar not refreshed: {report.calendar_error}")
    for attempt in report.attempts:
        detail = f", next attempt {_when(attempt.next_attempt_at)}" if attempt.outcome == "retrying" else ""
        lines.append(
            f"  {attempt.year} {attempt.meeting_name} {attempt.session_name} (session {attempt.session_key}):"
            f" attempt {attempt.attempt} {attempt.status} -> {attempt.outcome}{detail}"
        )
    lines += [
        f"  ALERT: gave up on session {a.session_key} ({a.meeting_name} {a.session_name})"
        for a in report.alerts
    ]
    lines += [f"  debrief: {d.year} {d.meeting_name} (session {d.session_key})" for d in report.debriefs]
    lines.append(f"  {report.waiting} sessions waiting; next attempt {_when(report.next_attempt_at)}")
    return "\n".join(lines)


def format_schedule(year: int, loads: list[ScheduledLoad]) -> str:
    """The schedule as a table."""
    if not loads:
        return f"no schedule for {year} yet: run pitwall-ingest schedule tick"
    lines = [
        f"{'session':>8}  {'meeting':<28} {'name':<18} {'state':<8} {'why':<13} {'tries':>5}  next attempt"
    ]
    for load in loads:
        why = load.last_status or "-"
        lines.append(
            f"{load.session_key:>8}  {load.entry.meeting_name[:28]:<28} {load.entry.session_name[:18]:<18}"
            f" {load.state:<8} {why:<13} {load.attempts:>5}  {_when(load.next_attempt_at)}"
        )
    counts: dict[str, int] = {}
    for load in loads:
        counts[load.state] = counts.get(load.state, 0) + 1
    lines.append("  ".join(f"{state}: {count}" for state, count in sorted(counts.items())))
    lines.append(
        "skipped means not loaded on purpose: missed = already history when first seen (use backfill),"
        " not_scheduled = a session type not in SCHEDULE_SESSIONS, cancelled. See docs/automation.md."
    )
    return "\n".join(lines)


def format_debriefs(year: int, debriefs: list[Debrief]) -> str:
    """The season's debriefs as a table."""
    if not debriefs:
        return f"no debriefs for {year} yet: they are written after each race (docs/automation.md)"
    lines = [f"{'session':>8}  {'race':<34} {'status':<8} {'checked':<8} {'tries':>5}  written"]
    for d in debriefs:
        checked = "-" if d.grounded is None else ("yes" if d.grounded else "CHECK")
        lines.append(
            f"{d.race.session_key:>8}  {d.race.title[:34]:<34} {d.status:<8} {checked:<8} {d.attempts:>5}"
            f"  {_when(d.written_at)}"
        )
    return "\n".join(lines)


def format_requested(item: Requested) -> str:
    """One line per race of ``debrief request``."""
    race = item.race
    return (
        f"{race.session_key:>8}  {race.year} {race.meeting_name:<28} {item.result.upper():<10} {item.detail}"
    )


async def run_request(
    args: argparse.Namespace, debriefs_factory: DebriefsFactory, schedule_factory: ScheduleStoreFactory
) -> int:
    """``debrief request``: past races through n8n's workflow, one at a time."""
    settings = get_settings()
    with schedule_factory() as schedule:
        races = finished_races(schedule, args.year, datetime.now(UTC), first=args.first, last=args.last)
    if args.session_key is not None:
        races = [r for r in races if r.session_key == args.session_key]
    if not races:
        print(f"no finished {args.year} race to ask for", file=sys.stderr)
        return 1
    print(f"Asking for {len(races)} debrief(s), one at a time; each takes a few minutes.", flush=True)
    async with httpx.AsyncClient(timeout=30.0) as client:

        async def send(body: dict[str, Any]) -> None:
            response = await client.post(settings.debrief_webhook_url, json=body)
            response.raise_for_status()

        with debriefs_factory() as store:
            requester = DebriefRequester(
                store,
                send,
                sleep=asyncio.sleep,
                clock=time.monotonic,
                timeout_seconds=settings.debrief_wait_minutes * 60,
            )
            done = await requester.run(
                races, force=args.force, progress=lambda item: print(format_requested(item), flush=True)
            )
    bad = [d for d in done if d.result in ("failed", "timed out", "not sent")]
    print(f"\n{len(done) - len(bad)} of {len(done)} done. Review them in the UI, then approve.")
    return 1 if bad else 0


def run_export(
    args: argparse.Namespace, debriefs_factory: DebriefsFactory, schedule_factory: ScheduleStoreFactory
) -> int:
    """``debrief export``: approved debriefs as Markdown files and an index."""
    with schedule_factory() as schedule:
        races = [load.entry for load in schedule.season(args.year)]
    with debriefs_factory() as store:
        debriefs = store.season(args.year)
    statuses: tuple[Status, ...] = ("approved", "draft") if args.drafts else ("approved",)
    written = export(debriefs, races, args.out, statuses=statuses)
    for item in written:
        print(f"wrote {item.path}")
    print(f"{len(written)} debrief(s) and {args.out / 'README.md'}")
    return 0 if written else 1


def run_debriefs(args: argparse.Namespace, factory: DebriefsFactory) -> tuple[str, int]:
    """Run a ``debrief`` action; return what to print and the exit code."""
    with factory() as store:
        if args.action == "list":
            year = args.year or datetime.now(UTC).year
            return format_debriefs(year, store.season(year)), 0
        found = store.get(args.session_key)
    if found is None:
        return f"no debrief for session {args.session_key}", 1
    if not found.markdown:
        return f"debrief for session {args.session_key} is {found.status}" + (
            f": {found.error}" if found.error else ""
        ), 1
    return found.markdown.rstrip("\n"), 0


async def run_schedule(args: argparse.Namespace, factory: SchedulerFactory) -> tuple[str, int]:
    """Run a ``schedule`` action; return what to print and the exit code."""
    now = datetime.now(UTC)
    async with factory() as scheduler:
        if args.action == "tick":
            report = await scheduler.tick(args.now or now)
            text = json.dumps(asdict(report), indent=2, default=str) if args.json else format_tick(report)
            return text, 1 if report.alerts else 0
        if args.action == "show":
            year = args.year or now.year
            return format_schedule(year, scheduler.season(year)), 0
        try:
            load = scheduler.reset(args.session_key, now)
        except LookupError as exc:
            return str(exc), 1
        return f"session {load.session_key} ({load.entry.session_name}) will load at the next tick", 0


def main(
    argv: Sequence[str] | None = None,
    factory: LoaderFactory = open_loader,
    backfill_factory: BackfillerFactory = open_backfiller,
    schedule_factory: SchedulerFactory = open_scheduler,
    debriefs_factory: DebriefsFactory = open_debriefs,
    schedule_store_factory: ScheduleStoreFactory = open_schedule_store,
) -> int:
    """Entry point of the ``pitwall-ingest`` command; returns the exit code."""
    args = build_parser().parse_args(argv)
    try:
        # agent-core: settings (fails fast with a readable message), structured logging
        # with correlation ids, and Langfuse tracing when its keys are set.
        bootstrap(Settings)
    except SettingsError as exc:
        print(exc, file=sys.stderr)
        return 2
    get_settings.cache_clear()  # the app and loader read the same, now validated, settings
    if args.command in (None, "serve"):
        import uvicorn

        from pitwall_ingest.api.app import create_app

        host = os.environ.get("HOST", "127.0.0.1")
        port = int(os.environ.get("PORT", "8000"))
        uvicorn.run(create_app(), host=host, port=port)
        return 0

    if args.command == "debrief" and args.action == "request":
        try:
            return asyncio.run(run_request(args, debriefs_factory, schedule_store_factory))
        except (LookupError, httpx.HTTPError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    if args.command == "debrief" and args.action == "export":
        return run_export(args, debriefs_factory, schedule_store_factory)
    if args.command == "debrief":
        text, code = run_debriefs(args, debriefs_factory)
        print(text)
        return code

    if args.command == "schedule":
        text, code = asyncio.run(run_schedule(args, schedule_factory))
        print(text)
        return code

    if args.command == "backfill":
        try:
            backfill = asyncio.run(
                run_backfill(args.first_year, args.last_year, args.sessions, args.reload, backfill_factory)
            )
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 2
        print(format_backfill(backfill))
        return 1 if backfill.failed else 0

    reports = asyncio.run(run_load(args.session_key, args.meeting_key, factory))
    if args.json:
        print(json.dumps([asdict(report) for report in reports], indent=2, default=str))
    else:
        print("\n".join(format_report(report) for report in reports))
    return 1 if any(report.status == "failed" for report in reports) else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
