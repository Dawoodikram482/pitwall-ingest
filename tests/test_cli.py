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
from pitwall_ingest.services.schedule import Scheduler
from pitwall_ingest.wiring import BackfillerFactory, LoaderFactory, SchedulerFactory
from tests.fakes import MEETING_KEY, RACE_KEY, FixtureSource, MemoryScheduleStore, MemoryStore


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


def schedule_factory_for(schedule: MemoryScheduleStore, **source: Any) -> SchedulerFactory:
    sessions = MemoryStore()

    @asynccontextmanager
    async def factory() -> AsyncIterator[Scheduler]:
        yield Scheduler(FixtureSource(**source), sessions, schedule, loads_per_tick=10)

    return factory


def test_schedule_tick_show_and_reset(capsys: pytest.CaptureFixture[str]) -> None:
    schedule = MemoryScheduleStore()
    factory = schedule_factory_for(schedule)

    assert main(["schedule", "show", "--year", "2026"], schedule_factory=factory) == 0
    assert "no schedule for 2026 yet" in capsys.readouterr().out
    assert main(["schedule", "tick", "--now", "2026-10-11T20:00:00"], schedule_factory=factory) == 0
    tick = capsys.readouterr().out
    assert "tick at 2026-10-11 20:00 UTC: calendar 5 sessions" in tick
    assert "2026 Singapore Grand Prix Race (session 11388): attempt 1 ok -> loaded" in tick
    assert "debrief: 2026 Singapore Grand Prix (session 11388)" in tick
    assert "next attempt 2026-10-11 20:30 UTC" in tick
    assert main(["schedule", "show", "--year", "2026"], schedule_factory=factory) == 0
    shown = capsys.readouterr().out
    assert "Singapore Grand Prix" in shown
    assert "skipped  not_scheduled" in shown
    assert "done: 1  skipped: 1  waiting: 3" in shown
    assert "skipped means not loaded on purpose" in shown
    assert main(["schedule", "reset", "--session-key", str(RACE_KEY)], schedule_factory=factory) == 0
    assert "will load at the next tick" in capsys.readouterr().out
    assert main(["schedule", "reset", "--session-key", "1"], schedule_factory=factory) == 1


def test_schedule_tick_exits_1_when_it_gives_up(capsys: pytest.CaptureFixture[str]) -> None:
    schedule = MemoryScheduleStore()
    factory = schedule_factory_for(schedule, fail_on="laps")
    codes = [
        main(["schedule", "tick", "--now", f"2026-10-1{day}T20:00:00Z"], schedule_factory=factory)
        for day in range(1, 7)
    ]

    assert codes[-1] == 0
    assert 1 in codes
    assert "ALERT: gave up on session 11388" in capsys.readouterr().out


def test_schedule_tick_json_and_busy(capsys: pytest.CaptureFixture[str]) -> None:
    factory = schedule_factory_for(MemoryScheduleStore(locked=True))

    assert main(["schedule", "tick", "--json"], schedule_factory=factory) == 0
    assert '"busy": true' in capsys.readouterr().out
    assert main(["schedule", "tick"], schedule_factory=factory) == 0
    assert "another tick is running" in capsys.readouterr().out
