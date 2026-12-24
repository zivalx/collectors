"""HostPacer: per-host spacing and server-imposed pauses."""

import asyncio

import pytest

from connectors.common.pacing import MAX_PAUSE, HostPacer
from tests.support import FakeClock, RecordingSleep


async def test_two_per_second_spaces_calls():
    clock = FakeClock()
    sleep = RecordingSleep(clock)
    p = HostPacer(clock=clock.monotonic)
    p.set_rate("h", 2.0)
    for _ in range(5):
        await p.acquire("h", sleep)
    assert clock.monotonic() - 1000.0 == pytest.approx(2.0)


async def test_unpaced_host_never_sleeps():
    clock = FakeClock()
    sleep = RecordingSleep(clock)
    p = HostPacer(clock=clock.monotonic)
    await p.acquire("other", sleep)
    assert sleep.calls == []


async def test_lower_rate_wins():
    p = HostPacer()
    p.set_rate("h", 5.0)
    p.set_rate("h", 1.0)
    p.set_rate("h", 3.0)
    assert p._interval["h"] == pytest.approx(1.0)


@pytest.mark.parametrize("rate", [0, -1.0, float("nan")])
def test_non_positive_rate_is_rejected(rate):
    with pytest.raises(ValueError):
        HostPacer().set_rate("h", rate)


async def test_pause_during_sleep_is_not_lost():
    clock = FakeClock()
    p = HostPacer(clock=clock.monotonic)
    p.set_rate("h", 1.0)
    paused = False

    async def sleep(s):  # a pause lands while the waiter sleeps
        nonlocal paused
        if not paused:
            p.pause("h", 10.0)
            paused = True
        clock.advance(s)

    await p.acquire("h", sleep)
    await p.acquire("h", sleep)
    assert clock.monotonic() - 1000.0 >= 10.0


async def test_pause_holds_an_unpaced_host():
    clock = FakeClock()
    sleep = RecordingSleep(clock)
    p = HostPacer(clock=clock.monotonic)
    p.pause("h", 4.0)
    await p.acquire("h", sleep)
    assert sleep.calls == [4.0]


def test_pause_capped_at_max_pause():
    clock = FakeClock()
    p = HostPacer(clock=clock.monotonic)
    p.pause("h", 99999)
    assert p._paused_until["h"] - clock.monotonic() == MAX_PAUSE


def test_pause_never_shortens():
    clock = FakeClock()
    p = HostPacer(clock=clock.monotonic)
    p.pause("h", 60.0)
    p.pause("h", 5.0)
    assert p._paused_until["h"] - clock.monotonic() == 60.0


def test_pacer_works_across_event_loops():
    p = HostPacer()
    p.set_rate("h", 200.0)

    async def contend():  # waiters overlap, which would bind an asyncio lock to the loop
        await asyncio.gather(*(p.acquire("h", asyncio.sleep) for _ in range(5)))

    asyncio.run(contend())
    asyncio.run(contend())  # no RuntimeError


def test_paused_for_reports_the_remaining_pause():
    clock = FakeClock()
    p = HostPacer(clock=clock.monotonic)
    assert p.paused_for("h") == 0.0
    p.pause("h", 10.0)
    clock.advance(4)
    assert p.paused_for("h") == pytest.approx(6.0)
    clock.advance(20)
    assert p.paused_for("h") == 0.0
