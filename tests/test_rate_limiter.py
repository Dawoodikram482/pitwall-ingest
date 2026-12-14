"""The sliding-window rate limiter, with a fake clock (no real waiting)."""

import asyncio

import pytest

from pitwall_ingest.adapters.openf1 import SlidingWindowRateLimiter


class FakeTime:
    """A clock that only moves when the limiter sleeps."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(round(seconds, 6))
        self.now += seconds


def limiter(fake: FakeTime, per_second: int, per_minute: int) -> SlidingWindowRateLimiter:
    return SlidingWindowRateLimiter(per_second, per_minute, clock=fake.clock, sleep=fake.sleep)


async def test_calls_within_the_limit_do_not_wait() -> None:
    fake = FakeTime()
    gate = limiter(fake, per_second=3, per_minute=30)

    for _ in range(3):
        await gate.acquire()

    assert fake.sleeps == []


async def test_the_per_second_limit_waits_for_the_oldest_call_to_leave() -> None:
    fake = FakeTime()
    gate = limiter(fake, per_second=2, per_minute=100)

    await gate.acquire()
    fake.now = 0.3
    await gate.acquire()
    await gate.acquire()  # third call within a second of the first: wait until 1.0 s

    assert fake.sleeps == [0.7]
    assert fake.now == pytest.approx(1.0)


async def test_the_per_minute_limit_waits_a_minute_after_the_oldest_call() -> None:
    fake = FakeTime()
    gate = limiter(fake, per_second=100, per_minute=3)

    for _ in range(4):
        await gate.acquire()

    assert fake.sleeps == [60.0]


async def test_both_windows_hold_over_a_long_run() -> None:
    fake = FakeTime()
    gate = limiter(fake, per_second=2, per_minute=28)
    sent: list[float] = []

    for _ in range(100):
        await gate.acquire()
        sent.append(fake.now)

    for index, at in enumerate(sent):
        assert sum(1 for t in sent[index:] if t - at < 1.0) <= 2
        assert sum(1 for t in sent[index:] if t - at < 60.0) <= 28


async def test_concurrent_callers_are_let_through_one_at_a_time() -> None:
    fake = FakeTime()
    gate = limiter(fake, per_second=1, per_minute=100)
    order: list[int] = []

    async def call(number: int) -> None:
        await gate.acquire()
        order.append(number)

    await asyncio.gather(*(call(n) for n in range(3)))

    assert order == [0, 1, 2]
    assert fake.now == pytest.approx(2.0)


@pytest.mark.parametrize(("per_second", "per_minute"), [(0, 10), (2, 0)])
def test_limits_must_be_positive(per_second: int, per_minute: int) -> None:
    with pytest.raises(ValueError, match="at least 1"):
        SlidingWindowRateLimiter(per_second, per_minute)
