"""Parsing real (recorded) OpenF1 rows into the domain models."""

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, TypeAdapter

from pitwall_ingest.domain.f1 import (
    Driver,
    GridSlot,
    Interval,
    Lap,
    Meeting,
    PitStop,
    Position,
    RaceControlMessage,
    Session,
    SessionResult,
    Stint,
    WeatherSample,
    parse_gap,
)

FIXTURES = Path(__file__).parent / "fixtures" / "openf1"


def rows(name: str) -> list[dict[str, Any]]:
    data: list[dict[str, Any]] = json.loads((FIXTURES / f"{name}.json").read_text())
    return data


def parse(name: str, model: type[BaseModel]) -> list[Any]:
    return TypeAdapter(list[model]).validate_python(rows(name))  # type: ignore[valid-type]


@pytest.mark.parametrize(
    ("fixture", "model"),
    [
        ("meetings", Meeting),
        ("sessions", Session),
        ("drivers", Driver),
        ("laps", Lap),
        ("stints", Stint),
        ("pit", PitStop),
        ("race_control", RaceControlMessage),
        ("weather", WeatherSample),
        ("intervals", Interval),
        ("position", Position),
        ("session_result", SessionResult),
        ("session_result_qualifying", SessionResult),
        ("starting_grid", GridSlot),
    ],
)
def test_every_recorded_endpoint_parses(fixture: str, model: type[BaseModel]) -> None:
    parsed = parse(fixture, model)

    assert len(parsed) == len(rows(fixture)) > 0


def test_timestamps_are_timezone_aware_utc() -> None:
    lap = parse("laps", Lap)[0]

    assert lap.date_start is not None
    assert lap.date_start.utcoffset() == timedelta(0)


def test_meeting_gmt_offset_becomes_a_timedelta() -> None:
    singapore = next(m for m in parse("meetings", Meeting) if m.country_name == "Singapore")

    assert singapore.gmt_offset == timedelta(hours=8)


def test_retirement_lap_has_no_lap_time() -> None:
    laps = [lap for lap in parse("laps", Lap) if lap.driver_number == 5]

    assert laps[-1].lap_number == 8
    assert laps[-1].lap_duration is None


def test_rainfall_zero_or_one_becomes_a_bool() -> None:
    assert parse("weather", WeatherSample)[0].rainfall is False


def test_unknown_fields_are_ignored() -> None:
    lap = Lap.model_validate({**rows("laps")[0], "brand_new_field": 1})

    assert not hasattr(lap, "brand_new_field")


def test_qualifying_results_keep_the_last_phase_and_text_positions() -> None:
    results = parse("session_result_qualifying", SessionResult)
    pole, retired = results[0], results[-1]

    assert (pole.position, pole.duration, pole.gap_to_leader) == (1, 91.373, 0.0)
    assert (retired.position, retired.classification) == (None, "RT")
    assert retired.duration is None


def test_race_results_parse_lapped_gaps() -> None:
    gaps = {result.gap_to_leader for result in parse("session_result", SessionResult)}

    assert "+2 LAPS" in gaps


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (12.345, (12.345, 0)),
        (0, (0.0, 0)),
        ("+1 LAP", (None, 1)),
        ("+3 LAPS", (None, 3)),
        (None, (None, 0)),
    ],
)
def test_parse_gap(value: float | str | None, expected: tuple[float | None, int]) -> None:
    assert parse_gap(value) == expected


def test_parse_gap_rejects_unknown_text() -> None:
    with pytest.raises(ValueError, match="unrecognised gap"):
        parse_gap("DNF")
