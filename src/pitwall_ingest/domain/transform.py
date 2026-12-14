"""Turn source records into database rows, including the derived columns (ADR 4).

Pure functions: no I/O, so every rule here is unit-tested on small inputs.

Derived values:

- ``is_pit_in_lap``: the lap a pit stop happened on (OpenF1's pit ``lap_number`` is the
  in-lap; the next lap is flagged ``is_pit_out_lap``), or the lap before a pit-out lap.
- ``stint_number`` and ``tyre_age``: from the stint covering the lap;
  tyre age = age at stint start + laps since the stint started.
- ``position``, ``gap_to_leader_s``, ``laps_down``, ``interval_s``: the last sample at or
  before the end of the lap. A lap ends when the driver's next lap starts, or at
  ``date_start + lap_duration`` for the last lap.
- ``safety_car_periods``: from race control "DEPLOYED" and "ENDING" / "IN THIS LAP" messages.
"""

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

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

Row = dict[str, Any]

# Tables written for a session, in foreign-key order.
TABLE_ORDER = (
    "meetings",
    "sessions",
    "session_drivers",
    "laps",
    "stints",
    "pit_stops",
    "race_control",
    "safety_car_periods",
    "weather",
    "session_results",
    "starting_grid",
)


@dataclass
class SessionData:
    """Everything fetched from the source for one session."""

    meeting: Meeting
    session: Session
    drivers: list[Driver] = field(default_factory=list)
    laps: list[Lap] = field(default_factory=list)
    stints: list[Stint] = field(default_factory=list)
    pit_stops: list[PitStop] = field(default_factory=list)
    race_control: list[RaceControlMessage] = field(default_factory=list)
    weather: list[WeatherSample] = field(default_factory=list)
    intervals: list[Interval] = field(default_factory=list)
    positions: list[Position] = field(default_factory=list)
    results: list[SessionResult] = field(default_factory=list)
    grid: list[GridSlot] = field(default_factory=list)


@dataclass
class SessionRows:
    """Rows to write, per table, plus warnings raised while building them."""

    tables: dict[str, list[Row]]
    warnings: list[str]

    @property
    def total(self) -> int:
        """Number of rows across all tables."""
        return sum(len(rows) for rows in self.tables.values())


class _Timeline:
    """Values of one driver over time; answers "what was it at time t?"."""

    def __init__(self, points: Iterable[tuple[datetime, Any]]) -> None:
        ordered = sorted(points, key=lambda point: point[0])
        self._times = [time for time, _ in ordered]
        self._values = [value for _, value in ordered]

    def at(self, moment: datetime | None) -> Any:  # noqa: ANN401 - holds any value type
        """The last value at or before ``moment``; None if there is none."""
        if moment is None:
            return None
        index = bisect_right(self._times, moment)
        return self._values[index - 1] if index else None


def _per_driver[T](records: Iterable[T], driver: Callable[[T], int]) -> dict[int, list[T]]:
    grouped: dict[int, list[T]] = defaultdict(list)
    for record in records:
        grouped[driver(record)].append(record)
    return grouped


def lap_end_times(laps: Sequence[Lap]) -> dict[tuple[int, int], datetime | None]:
    """When each lap ended, keyed by (driver, lap)."""
    ends: dict[tuple[int, int], datetime | None] = {}
    for driver, driver_laps in _per_driver(laps, lambda lap: lap.driver_number).items():
        ordered = sorted(driver_laps, key=lambda lap: lap.lap_number)
        for current, following in zip(ordered, [*ordered[1:], None], strict=True):
            if following is not None and following.date_start is not None:
                end = following.date_start
            elif current.date_start is not None and current.lap_duration is not None:
                end = current.date_start + timedelta(seconds=current.lap_duration)
            else:
                end = None
            ends[(driver, current.lap_number)] = end
    return ends


def lap_rows(data: SessionData) -> list[Row]:
    """Lap rows with every derived column filled in."""
    pit_in = {(stop.driver_number, stop.lap_number) for stop in data.pit_stops}
    pit_in |= {(lap.driver_number, lap.lap_number - 1) for lap in data.laps if lap.is_pit_out_lap}
    stints = _per_driver(data.stints, lambda stint: stint.driver_number)
    positions = {
        driver: _Timeline((p.date, p.position) for p in records)
        for driver, records in _per_driver(data.positions, lambda p: p.driver_number).items()
    }
    gaps = {
        driver: _Timeline((i.date, i) for i in records)
        for driver, records in _per_driver(data.intervals, lambda i: i.driver_number).items()
    }
    ends = lap_end_times(data.laps)

    rows = []
    for lap in data.laps:
        stint = next(
            (s for s in stints.get(lap.driver_number, []) if s.lap_start <= lap.lap_number <= s.lap_end),
            None,
        )
        tyre_age = None
        if stint is not None and stint.tyre_age_at_start is not None:
            tyre_age = stint.tyre_age_at_start + (lap.lap_number - stint.lap_start)
        end = ends.get((lap.driver_number, lap.lap_number))
        position_timeline = positions.get(lap.driver_number)
        gap_timeline = gaps.get(lap.driver_number)
        sample: Interval | None = gap_timeline.at(end) if gap_timeline else None
        gap_s, laps_down = parse_gap(sample.gap_to_leader) if sample else (None, None)
        interval_s = parse_gap(sample.interval)[0] if sample else None
        rows.append(
            {
                "session_key": lap.session_key,
                "driver_number": lap.driver_number,
                "lap_number": lap.lap_number,
                "date_start": lap.date_start,
                "lap_duration": lap.lap_duration,
                "sector_1": lap.duration_sector_1,
                "sector_2": lap.duration_sector_2,
                "sector_3": lap.duration_sector_3,
                "i1_speed": lap.i1_speed,
                "i2_speed": lap.i2_speed,
                "st_speed": lap.st_speed,
                "is_pit_out_lap": lap.is_pit_out_lap,
                "is_pit_in_lap": (lap.driver_number, lap.lap_number) in pit_in,
                "stint_number": stint.stint_number if stint else None,
                "tyre_age": tyre_age,
                "position": position_timeline.at(end) if position_timeline else None,
                "gap_to_leader_s": gap_s,
                "laps_down": laps_down,
                "interval_s": interval_s,
            }
        )
    return rows


def safety_car_periods(messages: Sequence[RaceControlMessage]) -> list[Row]:
    """Safety car and VSC periods, from race control messages in time order."""
    periods: list[Row] = []
    open_periods: dict[str, Row] = {}
    for message in sorted(messages, key=lambda m: m.date):
        if message.category != "SafetyCar" or message.lap_number is None:
            continue
        text = message.message.upper()
        kind = "VSC" if text.startswith("VSC") or "VIRTUAL" in text else "SC"
        if "DEPLOYED" in text and kind not in open_periods:
            period = {
                "session_key": message.session_key,
                "kind": kind,
                "start_lap": message.lap_number,
                "end_lap": None,
            }
            open_periods[kind] = period
            periods.append(period)
        elif ("ENDING" in text or "IN THIS LAP" in text) and kind in open_periods:
            open_periods.pop(kind)["end_lap"] = message.lap_number
    return periods


def _dedupe(rows: list[Row], key: Sequence[str], table: str, warnings: list[str]) -> list[Row]:
    """Keep one row per key; Postgres cannot upsert the same key twice in one statement.

    Exact repeats (OpenF1 sometimes sends the same race control message twice) are dropped
    silently. Rows that share a key but differ keep the last one, with a warning.
    """
    unique: dict[tuple[Any, ...], Row] = {}
    conflicting = 0
    for row in rows:
        row_key = tuple(row[column] for column in key)
        if row_key in unique and unique[row_key] != row:
            conflicting += 1
        unique[row_key] = row
    if conflicting:
        warnings.append(f"{table}: {conflicting} rows shared a key with different values; kept the last")
    return list(unique.values())


def build_rows(data: SessionData, *, grid_session_key: int | None = None) -> SessionRows:
    """Every row to write for a session, keyed by table.

    Rows for drivers missing from the session's driver list are dropped with a warning,
    because the database refuses them (foreign key to ``session_drivers``).
    """
    warnings: list[str] = []
    session_key = data.session.session_key
    meeting, session = data.meeting, data.session
    known = {driver.driver_number for driver in data.drivers}

    def known_driver(table: str, rows: list[Row]) -> list[Row]:
        kept = [row for row in rows if row["driver_number"] in known]
        if dropped := sorted({row["driver_number"] for row in rows} - known):
            warnings.append(f"{table}: skipped rows for drivers not in the session: {dropped}")
        return kept

    tables: dict[str, list[Row]] = {
        "meetings": [
            {
                "meeting_key": meeting.meeting_key,
                "year": meeting.year,
                "meeting_name": meeting.meeting_name,
                "meeting_official_name": meeting.meeting_official_name,
                "country_code": meeting.country_code,
                "country_name": meeting.country_name,
                "location": meeting.location,
                "circuit_key": meeting.circuit_key,
                "circuit_short_name": meeting.circuit_short_name,
                "gmt_offset": meeting.gmt_offset,
                "date_start": meeting.date_start,
                "date_end": meeting.date_end,
            }
        ],
        "sessions": [
            {
                "session_key": session_key,
                "meeting_key": session.meeting_key,
                "session_type": session.session_type,
                "session_name": session.session_name,
                "date_start": session.date_start,
                "date_end": session.date_end,
            }
        ],
        "session_drivers": [
            {
                "session_key": session_key,
                "driver_number": d.driver_number,
                "name_acronym": d.name_acronym,
                "full_name": d.full_name,
                "team_name": d.team_name,
                "team_colour": d.team_colour,
            }
            for d in data.drivers
        ],
        "laps": lap_rows(data),
        "stints": [
            {
                "session_key": session_key,
                "driver_number": s.driver_number,
                "stint_number": s.stint_number,
                "compound": s.compound,
                "lap_start": s.lap_start,
                "lap_end": s.lap_end,
                "tyre_age_at_start": s.tyre_age_at_start,
            }
            for s in data.stints
        ],
        "pit_stops": [
            {
                "session_key": session_key,
                "driver_number": p.driver_number,
                "lap_number": p.lap_number,
                "date": p.date,
                "stop_duration": p.stop_duration,
                "lane_duration": p.lane_duration,
            }
            for p in data.pit_stops
        ],
        "race_control": [
            {
                "session_key": session_key,
                "date": m.date,
                "lap_number": m.lap_number,
                "category": m.category,
                "flag": m.flag,
                "scope": m.scope,
                "sector": m.sector,
                "driver_number": m.driver_number,
                "message": m.message,
            }
            for m in data.race_control
        ],
        "safety_car_periods": safety_car_periods(data.race_control),
        "weather": [
            {
                "session_key": session_key,
                "date": w.date,
                "air_temperature": w.air_temperature,
                "track_temperature": w.track_temperature,
                "humidity": w.humidity,
                "pressure": w.pressure,
                "rainfall": w.rainfall,
                "wind_speed": w.wind_speed,
                "wind_direction": w.wind_direction,
            }
            for w in data.weather
        ],
        "session_results": [
            {
                "session_key": session_key,
                "driver_number": r.driver_number,
                "position": r.position,
                "points": r.points,
                "number_of_laps": r.number_of_laps,
                "dnf": r.dnf,
                "dns": r.dns,
                "dsq": r.dsq,
                "duration_s": r.duration,
                "gap_to_leader_s": parse_gap(r.gap_to_leader)[0],
                "laps_down": parse_gap(r.gap_to_leader)[1],
            }
            for r in data.results
        ],
        "starting_grid": [
            {
                "session_key": session_key,
                "driver_number": g.driver_number,
                "position": g.position,
                "quali_lap_duration": g.lap_duration,
            }
            for g in data.grid
        ]
        if grid_session_key is not None
        else [],
    }

    for table in ("laps", "stints", "pit_stops", "session_results", "starting_grid"):
        tables[table] = known_driver(table, tables[table])

    keys = {
        "session_drivers": ("driver_number",),
        "laps": ("driver_number", "lap_number"),
        "stints": ("driver_number", "stint_number"),
        "pit_stops": ("driver_number", "lap_number"),
        "race_control": ("date", "message"),
        "safety_car_periods": ("kind", "start_lap"),
        "weather": ("date",),
        "session_results": ("driver_number",),
        "starting_grid": ("driver_number",),
    }
    for table, key in keys.items():
        tables[table] = _dedupe(tables[table], key, table, warnings)

    return SessionRows(tables=tables, warnings=warnings)
