"""The pitwall-ingest command line, with a fake loader."""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import pytest

from pitwall_ingest.cli import build_parser, format_report, main
from pitwall_ingest.services.backfill import Backfiller
from pitwall_ingest.services.loader import LoadReport, SessionLoader
from pitwall_ingest.wiring import BackfillerFactory, LoaderFactory
from tests.fakes import MEETING_KEY, RACE_KEY, FixtureSource, MemoryStore


def factory_for(source: FixtureSource) -> LoaderFactory:
    @asynccontextmanager
    async def factory() -> AsyncIterator[SessionLoader]:
        yield SessionLoader(source, MemoryStore())

    return factory


def test_load_needs_exactly_one_target() -> None:
    parser = build_parser()

    with pytest.raises(SystemExit):
        parser.parse_args(["load"])
    with pytest.raises(SystemExit):
        parser.parse_args(["load", "--session-key", "1", "--meeting-key", "2"])
    assert parser.parse_args(["load", "--session-key", "11388"]).session_key == RACE_KEY


def test_loading_a_session_prints_a_summary_and_exits_0(capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["load", "--session-key", str(RACE_KEY)], factory=factory_for(FixtureSource()))

    assert code == 0
    assert "session 11388 (Race): OK - 467 rows, 13 requests" in capsys.readouterr().out


def test_loading_a_weekend_prints_one_line_per_session(capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["load", "--meeting-key", str(MEETING_KEY)], factory=factory_for(FixtureSource()))

    out = capsys.readouterr().out
    assert code == 0
    assert out.count("session ") == 5
    assert "PARTIAL" in out
    assert "warning: drivers: the source returned no drivers" in out


def test_a_failed_load_exits_1_and_prints_the_error(capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["load", "--session-key", "1"], factory=factory_for(FixtureSource()))

    assert code == 1
    assert "error: SessionNotFoundError: session 1 not found" in capsys.readouterr().out


def test_json_output(capsys: pytest.CaptureFixture[str]) -> None:
    main(["load", "--session-key", str(RACE_KEY), "--json"], factory=factory_for(FixtureSource()))

    reports = json.loads(capsys.readouterr().out)
    assert reports[0]["status"] == "ok"
    assert reports[0]["rows_written"] == 467


def test_format_report_lists_warnings() -> None:
    report = LoadReport(run_id=3, session_key=1, status="partial", warnings=["a", "b"])

    assert format_report(report).splitlines()[1:] == ["  warning: a", "  warning: b"]


def backfill_factory_for(store: MemoryStore, **source: Any) -> BackfillerFactory:
    @asynccontextmanager
    async def factory() -> AsyncIterator[Backfiller]:
        yield Backfiller(FixtureSource(**source), store, now=lambda: datetime(2026, 12, 1, tzinfo=UTC))

    return factory


def test_backfill_prints_a_summary_and_resumes(capsys: pytest.CaptureFixture[str]) -> None:
    store = MemoryStore()
    args = ["backfill", "--from", "2026", "--to", "2026", "--sessions", "Race, Qualifying"]

    first = main(args, backfill_factory=backfill_factory_for(store))
    out = capsys.readouterr().out
    second = main(args, backfill_factory=backfill_factory_for(store))

    assert first == second == 0
    assert "backfill 2026-2026: 2 sessions loaded (1 ok, 1 partial, 0 failed), 0 skipped" in out
    assert "partial loads have warnings" in out
    assert "0 sessions loaded (0 ok, 0 partial, 0 failed), 2 skipped" in capsys.readouterr().out


def test_backfill_with_failures_exits_1_and_lists_them(capsys: pytest.CaptureFixture[str]) -> None:
    args = ["backfill", "--from", "2026", "--to", "2026", "--sessions", "Race"]

    code = main(args, backfill_factory=backfill_factory_for(MemoryStore(), fail_on="laps"))

    assert code == 1
    assert "failed: session 11388: RuntimeError: laps is down" in capsys.readouterr().out


def test_backfill_rejects_an_inverted_range(capsys: pytest.CaptureFixture[str]) -> None:
    code = main(
        ["backfill", "--from", "2026", "--to", "2023"], backfill_factory=backfill_factory_for(MemoryStore())
    )

    assert code == 2
    assert "after --to 2023" in capsys.readouterr().err


def test_backfill_needs_both_years() -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args(["backfill", "--from", "2023"])
