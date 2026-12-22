"""Async client for the OpenF1 API (https://openf1.org).

Behaviour, based on the PW-4 spike:

- Every request goes through a sliding-window rate limiter (default 2/s and 28/min,
  a margin below the free tier's 3/s and 30/min).
- HTTP 404 means "no rows" in OpenF1 and is returned as an empty list.
- Timeouts, connection errors, 5xx and 429 are retried with exponential backoff and full
  jitter; a 429's ``Retry-After`` header is honoured.
- Any other 4xx raises :class:`OpenF1RequestError` straight away.
- Responses for sessions that have finished are cached on disk forever, so development
  and re-runs never fetch them twice. A session counts as finished 30 minutes after its
  end, because OpenF1 serves it as live (paid tier) until then.
"""

import asyncio
import random
from collections.abc import Awaitable, Callable
from datetime import timedelta
from types import TracebackType
from typing import Any, Self, TypeVar

import httpx
from agent_core import get_logger
from pydantic import BaseModel, TypeAdapter, ValidationError

from pitwall_ingest.adapters.clock import SystemClock
from pitwall_ingest.adapters.openf1.cache import ResponseCache
from pitwall_ingest.adapters.openf1.errors import (
    OpenF1RequestError,
    OpenF1ResponseError,
    OpenF1UnavailableError,
)
from pitwall_ingest.adapters.openf1.rate_limiter import SlidingWindowRateLimiter
from pitwall_ingest.config import Settings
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
)
from pitwall_ingest.domain.ports import Clock

log = get_logger(__name__)

DEFAULT_BASE_URL = "https://api.openf1.org/v1"
FINISHED_AFTER = timedelta(minutes=30)

RecordT = TypeVar("RecordT", bound=BaseModel)
Row = dict[str, Any]


class _RetryableError(Exception):
    """A failure worth retrying; ``wait`` is the server's requested delay, if any."""

    def __init__(self, reason: str, wait: float | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.wait = wait


class OpenF1Client:
    """Typed, rate-limited, retrying, caching OpenF1 client.

    Implements :class:`~pitwall_ingest.domain.ports.F1DataSource`. Use it as an async
    context manager, or call :meth:`aclose` when done.
    """

    def __init__(
        self,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 30.0,
        limiter: SlidingWindowRateLimiter | None = None,
        cache: ResponseCache | None = None,
        max_attempts: int = 4,
        backoff_base: float = 1.0,
        backoff_max: float = 30.0,
        clock: Clock | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rng: random.Random | None = None,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        """Create a client. Every collaborator can be replaced, which the tests use."""
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        self._base_url = base_url.rstrip("/")
        self._limiter = limiter or SlidingWindowRateLimiter()
        self._cache = cache
        self._max_attempts = max_attempts
        self._backoff_base = backoff_base
        self._backoff_max = backoff_max
        self._clock = clock or SystemClock()
        self._sleep = sleep
        self._rng = rng or random.Random()  # noqa: S311 - jitter, not security
        self._owns_http = http is None
        self._http = http or httpx.AsyncClient(timeout=timeout, headers={"Accept": "application/json"})
        self._finished: set[int] = set()
        self._meetings: dict[int, Meeting | None] = {}
        self._weekends: dict[int, list[Session]] = {}
        self.requests_made = 0
        """HTTP requests sent so far (cache hits not counted); recorded per ingestion run."""
        self.cache_hits = 0

    @classmethod
    def from_settings(cls, settings: Settings) -> Self:
        """Build a client from the service settings (``OPENF1_*`` variables)."""
        return cls(
            base_url=settings.openf1_base_url,
            timeout=settings.openf1_timeout_seconds,
            limiter=SlidingWindowRateLimiter(
                settings.openf1_requests_per_second, settings.openf1_requests_per_minute
            ),
            cache=ResponseCache(settings.openf1_cache_dir) if settings.openf1_cache_dir else None,
            max_attempts=settings.openf1_max_attempts,
        )

    async def __aenter__(self) -> Self:
        """Enter the context; the HTTP client is already open."""
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Close the HTTP client if this client created it."""
        await self.aclose()

    async def aclose(self) -> None:
        """Close the HTTP client if this client created it."""
        if self._owns_http:
            await self._http.aclose()

    # ------------------------------------------------------------------ endpoints

    async def meetings(self, year: int) -> list[Meeting]:
        """Race weekends of one season."""
        return await self._fetch("meetings", {"year": year}, Meeting)

    async def meeting(self, meeting_key: int) -> Meeting | None:
        """One race weekend, or None if OpenF1 does not know it. Remembered per client."""
        if meeting_key not in self._meetings:
            found = await self._fetch("meetings", {"meeting_key": meeting_key}, Meeting)
            self._meetings[meeting_key] = found[0] if found else None
        return self._meetings[meeting_key]

    async def sessions(self, meeting_key: int) -> list[Session]:
        """Sessions of one race weekend; finished ones become cacheable.

        Remembered per client once every session of the weekend has finished, so loading a
        weekend session by session does not ask for the same list again and again.
        """
        if meeting_key in self._weekends:
            return self._weekends[meeting_key]
        sessions = await self._fetch("sessions", {"meeting_key": meeting_key}, Session)
        self._note_finished(sessions)
        if sessions and all(s.session_key in self._finished for s in sessions):
            self._weekends[meeting_key] = sessions
        return sessions

    async def season_sessions(self, year: int) -> list[Session]:
        """Every session of a season in one request: the race calendar. Never cached.

        The calendar changes (times move, sessions are added or cancelled), so it is always
        fetched fresh; it is one small request.
        """
        sessions = await self._fetch("sessions", {"year": year}, Session)
        self._note_finished(sessions)
        return sessions

    async def session(self, session_key: int) -> Session | None:
        """One session, or None if OpenF1 does not know it; cacheable once finished."""
        found = await self._fetch("sessions", {"session_key": session_key}, Session)
        self._note_finished(found)
        return found[0] if found else None

    def is_finished(self, session: Session) -> bool:
        """True once a session ended more than 30 minutes ago (OpenF1 serves it as live until then)."""
        return session.date_end is not None and session.date_end + FINISHED_AFTER <= self._clock.now()

    def _note_finished(self, sessions: list[Session]) -> None:
        for session in sessions:
            if self.is_finished(session):
                self._finished.add(session.session_key)

    def mark_finished(self, session_key: int) -> None:
        """Treat a session as finished (cacheable) without fetching its metadata first."""
        self._finished.add(session_key)

    async def drivers(self, session_key: int) -> list[Driver]:
        """Drivers in a session, with their team."""
        return await self._session_data("drivers", session_key, Driver)

    async def laps(self, session_key: int) -> list[Lap]:
        """Every lap by every driver."""
        return await self._session_data("laps", session_key, Lap)

    async def stints(self, session_key: int) -> list[Stint]:
        """Tyre stints."""
        return await self._session_data("stints", session_key, Stint)

    async def pit_stops(self, session_key: int) -> list[PitStop]:
        """Pit stops."""
        return await self._session_data("pit", session_key, PitStop)

    async def race_control(self, session_key: int) -> list[RaceControlMessage]:
        """Race control messages."""
        return await self._session_data("race_control", session_key, RaceControlMessage)

    async def weather(self, session_key: int) -> list[WeatherSample]:
        """Weather samples."""
        return await self._session_data("weather", session_key, WeatherSample)

    async def intervals(self, session_key: int) -> list[Interval]:
        """Gap samples for every driver (the largest response: about 4 MB per race)."""
        return await self._session_data("intervals", session_key, Interval)

    async def positions(self, session_key: int) -> list[Position]:
        """Position changes."""
        return await self._session_data("position", session_key, Position)

    async def session_results(self, session_key: int) -> list[SessionResult]:
        """Final classification."""
        return await self._session_data("session_result", session_key, SessionResult)

    async def starting_grid(self, qualifying_session_key: int) -> list[GridSlot]:
        """Starting grid, which OpenF1 files under the qualifying session."""
        return await self._session_data("starting_grid", qualifying_session_key, GridSlot)

    # ------------------------------------------------------------------ internals

    async def _session_data(self, endpoint: str, session_key: int, model: type[RecordT]) -> list[RecordT]:
        return await self._fetch(
            endpoint,
            {"session_key": session_key},
            model,
            cacheable=session_key in self._finished,
        )

    async def _fetch(
        self,
        endpoint: str,
        params: dict[str, Any],
        model: type[RecordT],
        *,
        cacheable: bool = False,
    ) -> list[RecordT]:
        rows = self._cache.get(endpoint, params) if cacheable and self._cache else None
        if rows is not None:
            self.cache_hits += 1
            log.debug("openf1 cache hit", endpoint=endpoint, params=params)
        else:
            rows = await self._get_with_retries(endpoint, params)
            if cacheable and self._cache:
                self._cache.set(endpoint, params, rows)
        try:
            return TypeAdapter(list[model]).validate_python(rows)  # type: ignore[valid-type]
        except ValidationError as exc:
            raise OpenF1ResponseError(endpoint, str(exc)) from exc

    async def _get_with_retries(self, endpoint: str, params: dict[str, Any]) -> list[Row]:
        reason = ""
        for attempt in range(1, self._max_attempts + 1):
            try:
                return await self._get_once(endpoint, params)
            except _RetryableError as exc:
                reason = exc.reason
                if attempt == self._max_attempts:
                    break
                wait = exc.wait if exc.wait is not None else self._backoff(attempt)
                log.warning(
                    "openf1 request failed, retrying",
                    endpoint=endpoint,
                    attempt=attempt,
                    reason=reason,
                    wait=wait,
                )
                await self._sleep(wait)
        raise OpenF1UnavailableError(endpoint, self._max_attempts, reason)

    async def _get_once(self, endpoint: str, params: dict[str, Any]) -> list[Row]:
        await self._limiter.acquire()
        self.requests_made += 1
        try:
            response = await self._http.get(f"{self._base_url}/{endpoint}", params=params)
        except httpx.TimeoutException as exc:
            raise _RetryableError("timed out") from exc
        except httpx.TransportError as exc:
            raise _RetryableError(f"connection error: {type(exc).__name__}") from exc

        status = response.status_code
        if status == 404:
            return []  # OpenF1 answers 404 {"detail": "No results found."} for no rows
        if status == 429:
            raise _RetryableError("rate limited (HTTP 429)", _retry_after(response))
        if status >= 500:
            raise _RetryableError(f"server error (HTTP {status})")
        if status >= 400:
            raise OpenF1RequestError(endpoint, status, response.text[:300])
        try:
            data = response.json()
        except ValueError as exc:
            raise _RetryableError("response is not JSON") from exc
        if not isinstance(data, list):
            raise OpenF1ResponseError(endpoint, f"expected a list, got {type(data).__name__}")
        return data

    def _backoff(self, attempt: int) -> float:
        """Exponential backoff with full jitter: random in [0, base * 2^(attempt-1)]."""
        ceiling = min(self._backoff_max, self._backoff_base * 2 ** (attempt - 1))
        return self._rng.uniform(0, ceiling)


def _retry_after(response: httpx.Response) -> float | None:
    """The ``Retry-After`` header in seconds, if present and numeric."""
    value = response.headers.get("retry-after")
    try:
        return max(0.0, float(value)) if value is not None else None
    except ValueError:
        return None
