"""Live check of the OpenF1 client: fetch one whole race and print what came back.

Not run in CI (CI makes no live calls). Run it by hand:

    uv run python examples/fetch_race.py                # 2026 Singapore Grand Prix
    uv run python examples/fetch_race.py 2025 Monaco

A second run is served from the cache in .cache/openf1 and sends only 2 requests.
"""

import asyncio
import sys
import time

from pitwall_ingest.adapters.openf1 import OpenF1Client
from pitwall_ingest.config import get_settings


async def main(year: int, country: str) -> int:
    """Fetch every endpoint for one race; return a process exit code."""
    async with OpenF1Client.from_settings(get_settings()) as client:
        started = time.perf_counter()
        meetings = [
            m
            for m in await client.meetings(year)
            if country.lower() in (m.country_name or "").lower()
            and "grand prix" in m.meeting_name.lower()  # skips pre-season testing
        ]
        if not meetings:
            print(f"No {year} meeting in {country}")
            return 1
        meeting = meetings[0]
        sessions = await client.sessions(meeting.meeting_key)
        race = next(s for s in sessions if s.session_name == "Race")
        quali = next(s for s in sessions if s.session_name == "Qualifying")
        print(f"{meeting.meeting_name} {year}: race session {race.session_key}")

        counts = {
            "drivers": len(await client.drivers(race.session_key)),
            "laps": len(await client.laps(race.session_key)),
            "stints": len(await client.stints(race.session_key)),
            "pit stops": len(await client.pit_stops(race.session_key)),
            "race control": len(await client.race_control(race.session_key)),
            "weather": len(await client.weather(race.session_key)),
            "intervals": len(await client.intervals(race.session_key)),
            "positions": len(await client.positions(race.session_key)),
            "results": len(await client.session_results(race.session_key)),
            "grid": len(await client.starting_grid(quali.session_key)),
            "quali results": len(await client.session_results(quali.session_key)),
        }
        for name, count in counts.items():
            print(f"  {name:<14} {count:>6}")
        print(
            f"{client.requests_made} requests, {client.cache_hits} cache hits, "
            f"{time.perf_counter() - started:.1f} s"
        )
    return 0


if __name__ == "__main__":
    args = sys.argv[1:]
    sys.exit(asyncio.run(main(int(args[0]) if args else 2026, args[1] if len(args) > 1 else "Singapore")))
