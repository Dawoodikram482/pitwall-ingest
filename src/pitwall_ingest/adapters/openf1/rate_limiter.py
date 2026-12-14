"""A sliding-window rate limiter for async code."""

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable


class SlidingWindowRateLimiter:
    """Allows at most ``per_second`` calls in any 1 s and ``per_minute`` in any 60 s.

    It remembers when each call was let through and, when a window is full, waits until
    the oldest call in it has left. Calls are let through one at a time, in order.

    The PW-4 spike found that OpenF1 still answers HTTP 429 when a client sends exactly
    3 requests per second, because its window and ours do not line up, so the defaults
    keep a margin below the published 3/s and 30/min.
    """

    def __init__(
        self,
        per_second: int = 2,
        per_minute: int = 28,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        """Create a limiter; ``clock`` and ``sleep`` are replaceable for tests."""
        if per_second < 1 or per_minute < 1:
            raise ValueError("rate limits must be at least 1")
        self._windows = ((1.0, per_second), (60.0, per_minute))
        self._sent: deque[float] = deque()
        self._clock = clock
        self._sleep = sleep
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        """Wait until one more call fits in both windows, then record it."""
        async with self._lock:
            while (wait := self._wait_time(self._clock())) > 0:
                await self._sleep(wait)
            self._sent.append(self._clock())

    def _wait_time(self, now: float) -> float:
        """Seconds until a call is allowed at ``now``; 0 if it is allowed already."""
        while self._sent and now - self._sent[0] >= 60.0:
            self._sent.popleft()
        wait = 0.0
        for window, limit in self._windows:
            in_window = [sent for sent in self._sent if now - sent < window]
            if len(in_window) >= limit:
                wait = max(wait, window - (now - in_window[-limit]))
        return wait
