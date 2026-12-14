"""Data-quality checks run on every load.

A failed check never stops a load: it adds a warning, and the run is marked "partial"
so the problem is visible in ``ingestion_runs``. Values the database would reject
(zero or negative lap times) are cleared before writing, with a warning.

The checks come from the PW-4 spike and the PW-6 follow-up (e.g. 2023 Bahrain has stints
but no pit stops in OpenF1).
"""

from collections import defaultdict
from statistics import median

from pitwall_ingest.domain.transform import SessionData, SessionRows

RACE_SESSION_NAMES = ("Race", "Sprint")
# A lap this much faster than the session median cannot be a real lap.
FAST_LAP_FACTOR = 0.5


def is_race(data: SessionData) -> bool:
    """Races and sprints: the sessions with a distance, a grid and a classification."""
    return data.session.session_name in RACE_SESSION_NAMES


def check(data: SessionData, rows: SessionRows) -> list[str]:
    """Run every check; return the warnings (empty when all is well)."""
    warnings: list[str] = []
    warnings += _impossible_lap_times(rows)
    warnings += _inverted_stints(rows)
    if not rows.tables["session_drivers"]:
        warnings.append("drivers: the source returned no drivers, so no driver data was loaded")
        return warnings
    if not data.laps:
        warnings.append("laps: the source returned no laps")
        return warnings
    warnings += _laps_cover_race_distance(data)
    warnings += _stints_cover_every_lap(data)
    warnings += _pit_stops_present(data, rows)
    if is_race(data) and not data.results:
        warnings.append("results: the source returned no classification")
    if is_race(data) and not rows.tables["starting_grid"]:
        warnings.append("starting_grid: no starting grid found")
    return warnings


def _impossible_lap_times(rows: SessionRows) -> list[str]:
    """Clear zero or negative lap times; flag laps far slower or faster than the median."""
    laps = rows.tables["laps"]
    warnings = []
    cleared = []
    for lap in laps:
        if lap["lap_duration"] is not None and lap["lap_duration"] <= 0:
            cleared.append((lap["driver_number"], lap["lap_number"]))
            lap["lap_duration"] = None
    if cleared:
        warnings.append(f"laps: cleared {len(cleared)} zero or negative lap times: {cleared[:5]}")

    times = [lap["lap_duration"] for lap in laps if lap["lap_duration"] is not None]
    if times:
        typical = median(times)
        too_fast = [
            (lap["driver_number"], lap["lap_number"])
            for lap in laps
            if lap["lap_duration"] is not None and lap["lap_duration"] < typical * FAST_LAP_FACTOR
        ]
        if too_fast:
            warnings.append(
                f"laps: {len(too_fast)} lap times under half the median ({typical:.1f} s): {too_fast[:5]}"
            )
    return warnings


def _inverted_stints(rows: SessionRows) -> list[str]:
    """Drop stints that end before they start; the database would refuse the whole session.

    OpenF1 returns these now and then (e.g. 2026 sessions 11291, 11299, 11731: a stint from
    lap 3 to lap 2), apparently for tyre sets fitted and removed without a lap run on them.
    """
    stints = rows.tables["stints"]
    inverted = [s for s in stints if s["lap_end"] < s["lap_start"]]
    if not inverted:
        return []
    rows.tables["stints"] = [s for s in stints if s["lap_end"] >= s["lap_start"]]
    detail = [(s["driver_number"], s["stint_number"], s["lap_start"], s["lap_end"]) for s in inverted]
    return [f"stints: dropped {len(inverted)} stints that end before they start: {detail[:5]}"]


def _laps_cover_race_distance(data: SessionData) -> list[str]:
    """Every classified driver has as many laps as the results say."""
    if not is_race(data):
        return []
    recorded: dict[int, int] = defaultdict(int)
    for lap in data.laps:
        recorded[lap.driver_number] = max(recorded[lap.driver_number], lap.lap_number)
    short = [
        f"{result.driver_number} ({recorded.get(result.driver_number, 0)} of {result.number_of_laps})"
        for result in data.results
        if result.number_of_laps is not None and recorded.get(result.driver_number, 0) < result.number_of_laps
    ]
    if short:
        return [f"laps: fewer laps than the classification says for drivers {', '.join(short)}"]
    return []


def _stints_cover_every_lap(data: SessionData) -> list[str]:
    """Every completed lap belongs to a stint (a retirement lap may not)."""
    if not data.stints:
        return ["stints: the source returned no stints"]
    stints: dict[int, list[tuple[int, int]]] = defaultdict(list)
    for stint in data.stints:
        stints[stint.driver_number].append((stint.lap_start, stint.lap_end))
    uncovered: dict[int, int] = defaultdict(int)
    for lap in data.laps:
        if lap.lap_duration is None:
            continue  # retirement or incomplete lap: no stint expected
        if not any(start <= lap.lap_number <= end for start, end in stints[lap.driver_number]):
            uncovered[lap.driver_number] += 1
    if uncovered:
        detail = ", ".join(f"{driver} ({count})" for driver, count in sorted(uncovered.items()))
        return [f"stints: completed laps outside any stint for drivers {detail}"]
    return []


def _pit_stops_present(data: SessionData, rows: SessionRows) -> list[str]:
    """Drivers who changed tyres in a race must have pit stops (counting only valid stints)."""
    if not is_race(data):
        return []
    stint_counts: dict[int, int] = defaultdict(int)
    for stint in rows.tables["stints"]:
        stint_counts[stint["driver_number"]] += 1
    pitted = {stop.driver_number for stop in data.pit_stops}
    missing = sorted(d for d, count in stint_counts.items() if count > 1 and d not in pitted)
    if missing:
        return [f"pit_stops: drivers with several stints but no pit stops: {missing}"]
    return []
