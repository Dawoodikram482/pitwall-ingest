"""Building rows and derived columns from source records."""

from datetime import UTC, datetime, timedelta

import pytest

from pitwall_ingest.domain.f1 import (
    Driver,
    Interval,
    Lap,
    Meeting,
    PitStop,
    Position,
    RaceControlMessage,
    Session,
    Stint,
)
from pitwall_ingest.domain.transform import (
    SessionData,
    build_rows,
    lap_end_times,
    safety_car_periods,
)

START = datetime(2026, 10, 11, 12, 0, tzinfo=UTC)
S = 11388


def at(seconds: float) -> datetime:
    return START + timedelta(seconds=seconds)


def lap(
    driver: int, number: int, start: float | None, duration: float | None, *, pit_out: bool = False
) -> Lap:
    return Lap(
        session_key=S,
        driver_number=driver,
        lap_number=number,
        date_start=at(start) if start is not None else None,
        lap_duration=duration,
        is_pit_out_lap=pit_out,
    )


def race(**records: object) -> SessionData:
    data = SessionData(
        meeting=Meeting(meeting_key=1, year=2026, meeting_name="Test GP", date_start=START),
        session=Session(
            session_key=S, meeting_key=1, session_type="Race", session_name="Race", date_start=START
        ),
        drivers=[
            Driver(session_key=S, driver_number=1, name_acronym="AAA", full_name="A A"),
            Driver(session_key=S, driver_number=2, name_acronym="BBB", full_name="B B"),
        ],
    )
    for name, value in records.items():
        setattr(data, name, value)
    return data


def laps_by_key(data: SessionData) -> dict[tuple[int, int], dict[str, object]]:
    return {(row["driver_number"], row["lap_number"]): row for row in build_rows(data).tables["laps"]}


def test_a_lap_ends_when_the_next_one_starts_or_after_its_duration() -> None:
    ends = lap_end_times([lap(1, 1, 0, 100), lap(1, 2, 101, 90), lap(1, 3, None, None)])

    assert ends[(1, 1)] == at(101)  # next lap's start wins over 0 + 100
    assert ends[(1, 2)] == at(191)  # last timed lap: start + duration
    assert ends[(1, 3)] is None


def test_pit_in_laps_come_from_pit_rows_and_from_the_lap_before_a_pit_out_lap() -> None:
    data = race(
        laps=[lap(1, n, n * 100, 100, pit_out=n == 4) for n in range(1, 6)]
        + [lap(2, n, n * 100, 100) for n in range(1, 4)],
        pit_stops=[PitStop(session_key=S, driver_number=2, lap_number=2, date=at(250))],
    )
    rows = laps_by_key(data)

    assert [n for n in range(1, 6) if rows[(1, n)]["is_pit_in_lap"]] == [3]
    assert [n for n in range(1, 4) if rows[(2, n)]["is_pit_in_lap"]] == [2]


def test_stint_and_tyre_age_come_from_the_covering_stint() -> None:
    data = race(
        laps=[lap(1, n, n * 100, 100) for n in range(1, 6)],
        stints=[
            Stint(
                session_key=S, driver_number=1, stint_number=1, lap_start=1, lap_end=3, tyre_age_at_start=0
            ),
            Stint(
                session_key=S, driver_number=1, stint_number=2, lap_start=4, lap_end=4, tyre_age_at_start=5
            ),
        ],
    )
    rows = laps_by_key(data)

    assert [(rows[(1, n)]["stint_number"], rows[(1, n)]["tyre_age"]) for n in range(1, 6)] == [
        (1, 0),
        (1, 1),
        (1, 2),
        (2, 5),
        (None, None),  # no stint covers lap 5
    ]


def test_position_and_gaps_are_the_last_sample_before_the_lap_ends() -> None:
    data = race(
        laps=[lap(1, 1, 0, 100), lap(1, 2, 100, 100)],
        positions=[
            Position(session_key=S, driver_number=1, date=at(0), position=3),
            Position(session_key=S, driver_number=1, date=at(150), position=2),
            Position(session_key=S, driver_number=1, date=at(250), position=1),  # after lap 2 ended
        ],
        intervals=[
            Interval(session_key=S, driver_number=1, date=at(95), gap_to_leader=5.5, interval=1.2),
            Interval(session_key=S, driver_number=1, date=at(199), gap_to_leader="+1 LAP", interval="+1 LAP"),
        ],
    )
    rows = laps_by_key(data)

    assert (rows[(1, 1)]["position"], rows[(1, 1)]["gap_to_leader_s"], rows[(1, 1)]["interval_s"]) == (
        3,
        5.5,
        1.2,
    )
    assert (rows[(1, 2)]["position"], rows[(1, 2)]["gap_to_leader_s"], rows[(1, 2)]["laps_down"]) == (
        2,
        None,
        1,
    )
    assert rows[(1, 2)]["interval_s"] is None


def test_laps_without_samples_have_no_position_or_gaps() -> None:
    rows = laps_by_key(race(laps=[lap(1, 1, 0, 100)]))

    assert (rows[(1, 1)]["position"], rows[(1, 1)]["gap_to_leader_s"], rows[(1, 1)]["laps_down"]) == (
        None,
        None,
        None,
    )


def message(
    lap_number: int | None, text: str, seconds: float, category: str = "SafetyCar"
) -> RaceControlMessage:
    return RaceControlMessage(
        session_key=S, date=at(seconds), category=category, message=text, lap_number=lap_number
    )


def test_safety_car_periods_pair_deployed_with_ending_messages() -> None:
    periods = safety_car_periods(
        [
            message(9, "VSC ENDING", 20),
            message(8, "VSC DEPLOYED", 10),  # out of order on purpose: sorted by time
            message(20, "SAFETY CAR DEPLOYED", 30),
            message(23, "SAFETY CAR IN THIS LAP", 40),
            message(30, "VIRTUAL SAFETY CAR DEPLOYED", 50),
            message(31, "TRACK CLEAR", 60, category="Flag"),
            message(None, "SAFETY CAR DEPLOYED", 70),  # no lap number: ignored
        ]
    )

    assert [(p["kind"], p["start_lap"], p["end_lap"]) for p in periods] == [
        ("VSC", 8, 9),
        ("SC", 20, 23),
        ("VSC", 30, None),  # still out when the session ended
    ]


def test_rows_for_unknown_drivers_are_dropped_with_a_warning() -> None:
    rows = build_rows(race(laps=[lap(1, 1, 0, 100), lap(99, 1, 0, 100)]))

    assert [row["driver_number"] for row in rows.tables["laps"]] == [1]
    assert rows.warnings == ["laps: skipped rows for drivers not in the session: [99]"]


def test_exact_duplicate_rows_are_dropped_silently() -> None:
    rows = build_rows(race(race_control=[message(1, "GREEN LIGHT", 0, "Flag")] * 2))

    assert len(rows.tables["race_control"]) == 1
    assert rows.warnings == []


def test_rows_sharing_a_key_but_differing_keep_the_last_with_a_warning() -> None:
    rows = build_rows(
        race(race_control=[message(1, "GREEN LIGHT", 0, "Flag"), message(2, "GREEN LIGHT", 0, "Flag")])
    )

    assert [row["lap_number"] for row in rows.tables["race_control"]] == [2]
    assert rows.warnings == ["race_control: 1 rows shared a key with different values; kept the last"]


@pytest.mark.parametrize(("grid_key", "expected"), [(11384, 1), (None, 0)])
def test_starting_grid_is_written_only_for_races(grid_key: int | None, expected: int) -> None:
    from pitwall_ingest.domain.f1 import GridSlot

    data = race(grid=[GridSlot(session_key=11384, driver_number=1, position=1)])

    rows = build_rows(data, grid_session_key=grid_key)

    assert len(rows.tables["starting_grid"]) == expected
    if expected:
        assert rows.tables["starting_grid"][0]["session_key"] == S  # stored under the race


def test_total_counts_every_row() -> None:
    rows = build_rows(race(laps=[lap(1, 1, 0, 100)]))

    assert rows.total == 1 + 1 + 2 + 1  # meeting, session, two drivers, one lap
