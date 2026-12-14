"""F1 session data, as returned by a data source (OpenF1 today).

One model per endpoint, with the fields Pit Wall uses. Unknown fields are ignored, so new
fields in the API never break parsing. Field names follow OpenF1, so the models document
the API too. Quirks found in the PW-4 spike are noted where they matter.
"""

from datetime import datetime, timedelta

from pydantic import BaseModel, ConfigDict, model_validator


class F1Record(BaseModel):
    """Base for every record: immutable, extra fields ignored."""

    model_config = ConfigDict(frozen=True, extra="ignore")


GapValue = float | str | None
"""A gap in seconds, or a lapped marker such as ``"+1 LAP"``, or nothing."""


class Meeting(F1Record):
    """A race weekend."""

    meeting_key: int
    year: int
    meeting_name: str
    meeting_official_name: str | None = None
    country_code: str | None = None
    country_name: str | None = None
    location: str | None = None
    circuit_key: int | None = None
    circuit_short_name: str | None = None
    gmt_offset: timedelta | None = None
    date_start: datetime
    date_end: datetime | None = None
    is_cancelled: bool = False


class Session(F1Record):
    """One practice, qualifying, sprint or race session."""

    session_key: int
    meeting_key: int
    session_type: str
    session_name: str
    date_start: datetime
    date_end: datetime | None = None
    year: int | None = None
    is_cancelled: bool = False


class Driver(F1Record):
    """A driver in one session."""

    session_key: int
    driver_number: int
    name_acronym: str
    full_name: str
    broadcast_name: str | None = None
    team_name: str | None = None
    team_colour: str | None = None


class Lap(F1Record):
    """One lap by one driver. ``lap_duration`` is null on the lap a driver retired on."""

    session_key: int
    driver_number: int
    lap_number: int
    date_start: datetime | None = None
    lap_duration: float | None = None
    duration_sector_1: float | None = None
    duration_sector_2: float | None = None
    duration_sector_3: float | None = None
    i1_speed: int | None = None
    i2_speed: int | None = None
    st_speed: int | None = None
    is_pit_out_lap: bool = False


class Stint(F1Record):
    """A run on one set of tyres."""

    session_key: int
    driver_number: int
    stint_number: int
    lap_start: int
    lap_end: int
    compound: str | None = None
    tyre_age_at_start: int | None = None


class PitStop(F1Record):
    """A pit stop. OpenF1's ``pit_duration`` equals ``lane_duration`` and is not kept."""

    session_key: int
    driver_number: int
    lap_number: int
    date: datetime
    stop_duration: float | None = None
    lane_duration: float | None = None


class RaceControlMessage(F1Record):
    """A race control message: flags, safety car, penalties, session status."""

    session_key: int
    date: datetime
    category: str
    message: str
    lap_number: int | None = None
    flag: str | None = None
    scope: str | None = None
    sector: int | None = None
    driver_number: int | None = None


class WeatherSample(F1Record):
    """Track weather, sampled about once a minute. ``rainfall`` arrives as 0 or 1."""

    session_key: int
    date: datetime
    air_temperature: float | None = None
    track_temperature: float | None = None
    humidity: float | None = None
    pressure: float | None = None
    rainfall: bool | None = None
    wind_speed: float | None = None
    wind_direction: int | None = None


class Interval(F1Record):
    """Gaps for one driver at one moment (every ~4 s)."""

    session_key: int
    driver_number: int
    date: datetime
    gap_to_leader: GapValue = None
    interval: GapValue = None


class Position(F1Record):
    """A driver's position from ``date`` on: one record per change, not per lap."""

    session_key: int
    driver_number: int
    date: datetime
    position: int


class SessionResult(F1Record):
    """A driver's classification at the end of a session.

    In qualifying OpenF1 gives ``duration`` and ``gap_to_leader`` as one value per phase
    (Q1, Q2, Q3); the last phase the driver set a time in is kept, since that decides the
    position. ``position`` can be text for unclassified drivers (e.g. ``"RT"``); it is then
    None and the text is kept in ``classification``.
    """

    session_key: int
    driver_number: int
    position: int | None = None
    classification: str | None = None
    points: float | None = None
    number_of_laps: int | None = None
    dnf: bool = False
    dns: bool = False
    dsq: bool = False
    duration: float | None = None
    gap_to_leader: GapValue = None

    @model_validator(mode="before")
    @classmethod
    def _normalise(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        data = dict(data)
        position = data.get("position")
        if isinstance(position, str) and not position.isdigit():
            data["position"] = None
            data["classification"] = position
        for field in ("duration", "gap_to_leader"):
            value = data.get(field)
            if isinstance(value, list):
                set_values = [v for v in value if v is not None]
                data[field] = set_values[-1] if set_values else None
        return data


class GridSlot(F1Record):
    """A starting grid position. OpenF1 returns these under the qualifying session."""

    session_key: int
    driver_number: int
    position: int
    lap_duration: float | None = None


def parse_gap(value: GapValue) -> tuple[float | None, int]:
    """Split a gap into seconds and laps down.

    ``12.3`` -> ``(12.3, 0)``; ``"+1 LAP"`` -> ``(None, 1)``; ``None`` -> ``(None, 0)``.
    """
    if value is None:
        return None, 0
    if isinstance(value, str):
        text = value.strip().upper().removeprefix("+").removesuffix("S").removesuffix(" LAP")
        if text.strip().isdigit():
            return None, int(text)
        raise ValueError(f"unrecognised gap value: {value!r}")
    return float(value), 0
