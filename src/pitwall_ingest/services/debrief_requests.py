"""Ask for debriefs of past races (PW-30): the same request n8n gets after a race, by hand.

After a race the scheduler's tick lists it under ``debriefs`` and n8n's *race debrief*
workflow writes it (docs/debriefs.md). Races that finished before that existed, such as the
end of the 2026 season, never get that tick. ``pitwall-ingest debrief request`` sends their
requests to the same workflow webhook, so they are written, stored and alerted on exactly
like any other debrief.

One race at a time: a debrief is four strategist questions, and on Groq's free tier two at
once only queue each other behind the per-minute limit. After each request the store is
polled until the debrief is written or failed (its ``attempts`` goes up and it is no longer
``writing``). A failure that says the models are rate limited stops the run: the next
request would fail the same way; run it again later.
"""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from pitwall_ingest.domain.debrief import Debrief
from pitwall_ingest.domain.ports import DebriefStore, ScheduleStore
from pitwall_ingest.domain.schedule import CalendarEntry

Send = Callable[[dict[str, Any]], Awaitable[None]]
Sleep = Callable[[float], Awaitable[None]]
Clock = Callable[[], float]

Result = Literal["written", "failed", "skipped", "timed out", "not sent"]


@dataclass(frozen=True)
class Requested:
    """What happened to one race's request."""

    race: CalendarEntry
    result: Result
    detail: str = ""
    debrief: Debrief | None = None


def finished_races(
    schedule: ScheduleStore, year: int, now: datetime, *, first: str | None = None, last: str | None = None
) -> list[CalendarEntry]:
    """The season's races that have ended, in date order, from ``first`` to ``last``.

    ``first`` and ``last`` match a meeting name, case-insensitively and in part
    ("United States", "abu dhabi").

    Raises:
        LookupError: ``first`` or ``last`` matches no race of the season.
    """
    races = sorted(
        (load.entry for load in schedule.season(year) if load.gets_debrief and load.entry.date_start < now),
        key=lambda entry: entry.date_start,
    )
    start = _index(races, first, year) if first else 0
    end = _index(races, last, year) if last else len(races) - 1
    return races[start : end + 1]


def _index(races: Sequence[CalendarEntry], name: str, year: int) -> int:
    wanted = name.casefold()
    for i, race in enumerate(races):
        if wanted in race.meeting_name.casefold():
            return i
    names = ", ".join(r.meeting_name for r in races) or "none (run `pitwall-ingest schedule tick` first)"
    raise LookupError(f"no {year} race matches {name!r}; the season's finished races: {names}")


class DebriefRequester:
    """Sends debrief requests one race at a time and waits for each to finish."""

    def __init__(
        self,
        debriefs: DebriefStore,
        send: Send,
        *,
        sleep: Sleep,
        clock: Clock,
        poll_seconds: float = 10.0,
        timeout_seconds: float = 900.0,
    ) -> None:
        self._debriefs = debriefs
        self._send = send
        self._sleep = sleep
        self._clock = clock
        self._poll = poll_seconds
        self._timeout = timeout_seconds

    async def run(
        self,
        races: Sequence[CalendarEntry],
        *,
        force: bool = False,
        progress: Callable[[Requested], None] = lambda r: None,
    ) -> list[Requested]:
        """Request each race in turn; stops early when the models are rate limited."""
        done: list[Requested] = []
        for i, race in enumerate(races):
            outcome = await self._one(race, force=force)
            done.append(outcome)
            progress(outcome)
            if outcome.result == "failed" and _rate_limited(outcome.detail):
                for later in races[i + 1 :]:
                    skipped = Requested(later, "not sent", "the models are rate limited; run it again later")
                    done.append(skipped)
                    progress(skipped)
                break
        return done

    async def _one(self, race: CalendarEntry, *, force: bool) -> Requested:
        before = self._debriefs.get(race.session_key)
        if before is not None and before.status in ("draft", "approved") and not force:
            return Requested(race, "skipped", f"already {before.status}", before)
        attempts = before.attempts if before is not None else 0
        await self._send(
            {
                "session_key": race.session_key,
                "meeting_name": race.meeting_name,
                "year": race.year,
                "force": force,
            }
        )
        deadline = self._clock() + self._timeout
        while self._clock() < deadline:
            await self._sleep(self._poll)
            now = self._debriefs.get(race.session_key)
            if now is None or now.attempts <= attempts or now.status == "writing":
                continue
            if now.status == "failed":
                return Requested(race, "failed", now.error or "no reason given", now)
            checked = "every number checked" if now.grounded else "some numbers need checking"
            return Requested(race, "written", checked, now)
        return Requested(
            race, "timed out", f"not written after {self._timeout / 60:.0f} min; see n8n's executions"
        )


def _rate_limited(error: str) -> bool:
    text = error.casefold()
    return "rate limit" in text or "429" in text
