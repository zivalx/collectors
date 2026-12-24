import asyncio
from datetime import timedelta

import pytest

from connectors.common.breaker import BreakerPolicy, CircuitBreaker
from connectors.common.exceptions import (
    Incomplete,
    NotFound,
    RateLimited,
    SourceCoolingDown,
    SourceDown,
)
from connectors.common.status import InMemoryStatusStore, SourceState
from tests.support import FakeClock


async def ok():
    return "ok"


async def boom():
    raise SourceDown("x")


async def not_found():
    raise NotFound("no such thing")


async def incomplete():
    raise Incomplete("short", got=1, required=2)


async def should_not_run():
    raise AssertionError("the source was called")


@pytest.fixture
def clock():
    return FakeClock()


def make(clock, store=None, **policy):
    return CircuitBreaker(
        "s",
        store=store if store is not None else InMemoryStatusStore(),
        policy=BreakerPolicy(**{"failure_threshold": 3, **policy}),
        now=clock.now,
    )


async def fail(breaker, times, fn=boom, error=SourceDown):
    for _ in range(times):
        with pytest.raises(error):
            await breaker.run(fn)


async def test_opens_after_threshold_and_refuses_without_call(clock):
    b = make(clock)
    calls = 0

    async def counted():
        nonlocal calls
        calls += 1
        raise SourceDown("x")

    await fail(b, 3, counted)
    with pytest.raises(SourceCoolingDown) as ei:
        await b.run(counted)
    assert calls == 3 and ei.value.until == clock.now() + timedelta(seconds=60)
    assert (await b.status()).state is SourceState.COOLING_DOWN


async def test_half_open_single_probe_success_closes(clock):
    b = make(clock)
    await fail(b, 3)
    clock.advance(61)
    assert await b.run(ok) == "ok"
    s = await b.status()
    assert s.state is SourceState.OK and s.consecutive_failures == 0 and s.cooldown_until is None


async def test_failed_probe_doubles_cooldown(clock):
    b = make(clock)
    await fail(b, 3)
    clock.advance(61)
    with pytest.raises(SourceDown):
        await b.run(boom)
    assert (await b.status()).cooldown_until == clock.now() + timedelta(seconds=120)


async def test_cooldown_capped_at_six_hours(clock):
    b = make(clock)
    for _ in range(12):
        await b.record_failure(SourceDown("x"))
    assert (await b.status()).cooldown_until - clock.now() == timedelta(hours=6)


async def test_huge_failure_count_stays_capped(clock):
    b = make(clock)
    for _ in range(1100):
        await b.record_failure(SourceDown("x"))
    assert (await b.status()).cooldown_until - clock.now() == timedelta(hours=6)


async def test_only_one_probe_in_flight(clock):
    b = make(clock)
    await fail(b, 3)
    clock.advance(61)
    started, release = asyncio.Event(), asyncio.Event()
    calls_during_probe = 0

    async def probe():
        nonlocal calls_during_probe
        calls_during_probe += 1
        started.set()
        await release.wait()
        return "ok"

    first = asyncio.create_task(b.run(probe))
    await started.wait()
    with pytest.raises(SourceCoolingDown):
        await b.run(probe)
    assert calls_during_probe == 1
    release.set()
    assert await first == "ok"


@pytest.mark.parametrize("interrupt", [asyncio.CancelledError, KeyboardInterrupt])
async def test_interrupted_probe_releases_flag_without_failure(clock, interrupt):
    b = make(clock)
    await fail(b, 3)
    clock.advance(61)

    async def interrupted():
        raise interrupt()

    with pytest.raises(interrupt):
        await b.run(interrupted)
    assert (await b.status()).consecutive_failures == 3
    assert await b.run(ok) == "ok"


async def test_retry_after_extends_cooldown(clock):
    b = make(clock)
    await fail(b, 2)

    async def limited():
        raise RateLimited("slow down", retry_after=900)

    await fail(b, 1, limited, RateLimited)
    assert (await b.status()).cooldown_until == clock.now() + timedelta(seconds=900)


async def test_not_found_counts_as_success(clock):
    b = make(clock)
    await fail(b, 2)
    with pytest.raises(NotFound):
        await b.run(not_found)
    s = await b.status()
    assert s.consecutive_failures == 0 and s.last_success_at == clock.now()


async def test_incomplete_recorded_but_does_not_trip(clock):
    b = make(clock)
    await fail(b, 5, incomplete, Incomplete)
    s = await b.status()
    assert s.state is SourceState.OK and s.last_failure_class == "Incomplete"


async def test_unmapped_exception_recorded_but_not_counted(clock):
    b = make(clock, failure_threshold=1)

    async def bug():
        raise TypeError("oops")

    await fail(b, 1, bug, TypeError)
    s = await b.status()
    assert (s.last_failure_class, s.consecutive_failures) == ("TypeError", 0)


async def test_last_error_is_redacted_and_truncated(clock):
    b = make(clock)
    await b.record_failure(SourceDown("https://h/p?apikey=KEY123 " + "a" * 400))
    s = await b.status()
    assert "KEY123" not in s.last_error and len(s.last_error) == 300


async def test_state_survives_restart_via_store(clock):
    store = InMemoryStatusStore()
    await fail(make(clock, store), 3)
    b2 = make(clock, store)
    with pytest.raises(SourceCoolingDown):
        await b2.run(should_not_run)


async def test_rereads_store_after_refresh_every(clock):
    store = InMemoryStatusStore()
    b1, b2 = make(clock, store), make(clock, store)
    assert await b2.run(ok) == "ok"
    await fail(b1, 3)
    clock.advance(31)
    with pytest.raises(SourceCoolingDown):
        await b2.run(should_not_run)


async def test_successes_persisted_at_most_once_per_interval(clock):
    store = InMemoryStatusStore()
    b = make(clock, store)
    await b.run(ok)
    first = clock.now()
    clock.advance(10)
    await b.run(ok)
    assert (await store.load("s")).last_success_at == first
    clock.advance(60)
    await b.run(ok)
    assert (await store.load("s")).last_success_at == clock.now()


async def test_failed_save_is_not_overwritten_by_stale_load(clock):
    class ReadOnly(InMemoryStatusStore):
        broken = False

        async def save(self, status):
            if self.broken:
                raise RuntimeError("read only")
            await super().save(status)

    store = ReadOnly()
    b = make(clock, store)
    await b.run(ok)
    store.broken = True
    await fail(b, 3)
    clock.advance(31)
    with pytest.raises(SourceCoolingDown):
        await b.run(should_not_run)
    store.broken = False
    clock.advance(31)
    await b.status()
    assert (await store.load("s")).consecutive_failures == 3


async def test_store_failure_does_not_break_call(clock, caplog):
    class Broken:
        async def load(self, s):
            raise RuntimeError("db down")

        async def save(self, st):
            raise RuntimeError("db down")

        async def load_all(self):
            raise RuntimeError("db down")

    b = CircuitBreaker("s", store=Broken(), now=clock.now)
    assert await b.run(ok) == "ok"
    assert "db down" in caplog.text


def test_breaker_works_across_event_loops():
    b = CircuitBreaker("s", store=InMemoryStatusStore())
    asyncio.run(b.run(ok))
    asyncio.run(b.run(ok))  # no RuntimeError
