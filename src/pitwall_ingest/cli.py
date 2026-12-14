"""Command line: ``pitwall-ingest serve`` and ``pitwall-ingest load``.

    pitwall-ingest load --session-key 11388     # one session
    pitwall-ingest load --meeting-key 1296      # every session of a race weekend
    pitwall-ingest backfill --from 2023 --to 2026 [--sessions Race,Qualifying] [--reload]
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
from collections.abc import Sequence
from dataclasses import asdict

from agent_core import SettingsError, bootstrap

from pitwall_ingest.config import Settings, get_settings
from pitwall_ingest.services.backfill import BackfillReport
from pitwall_ingest.services.loader import LoadReport
from pitwall_ingest.wiring import BackfillerFactory, LoaderFactory, open_backfiller, open_loader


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
    return parser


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


def main(
    argv: Sequence[str] | None = None,
    factory: LoaderFactory = open_loader,
    backfill_factory: BackfillerFactory = open_backfiller,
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
