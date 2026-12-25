import asyncio
import threading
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
from connectors.common.status import InMemoryStatusStore, SourceState, SourceStatus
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


async def fail_probes(breaker, clock, times):
    """Sit out each cool-down, then fail the probe."""
    for _ in range(times):
        clock.advance(6 * 3600 + 1)
        await fail(breaker, 1)


async def test_cooldown_capped_at_six_hours(clock):  # 12 consecutive failures, threshold 3
    b = make(clock)
    await fail(b, 3)
    await fail_probes(b, clock, 9)
    s = await b.status()
    assert s.consecutive_failures == 12
    assert s.cooldown_until - clock.now() == timedelta(hours=6)


async def test_huge_failure_count_stays_capped(clock):
    b = make(clock)
    await fail(b, 3)
    await fail_probes(b, clock, 1100)
    assert (await b.status()).cooldown_until - clock.now() == timedelta(hours=6)


async def test_concurrent_burst_opens_for_the_base_cooldown_only(clock):
    b = make(clock, failure_threshold=5)
    release = asyncio.Event()

    async def slow_boom():
        await release.wait()
        raise SourceDown("x")

    calls = [asyncio.create_task(b.run(slow_boom)) for _ in range(20)]
    await asyncio.sleep(0)
    release.set()
    results = await asyncio.gather(*calls, return_exceptions=True)
    assert all(isinstance(r, SourceDown) for r in results)
    s = await b.status()
    assert s.consecutive_failures == 5
    assert s.cooldown_until == clock.now() + timedelta(seconds=60)


async def test_failure_during_cooldown_only_updates_last_failure(clock):
    b = make(clock)
    await fail(b, 3)
    until = clock.now() + timedelta(seconds=60)
    clock.advance(5)
    await b.record_failure(RateLimited("late"))
    s = await b.status()
    assert (s.consecutive_failures, s.cooldown_until) == (3, until)
    assert (s.last_failure_class, s.last_failure_at, s.last_error) == (
        "RateLimited",
        clock.now(),
        "late",
    )


async def test_later_failure_never_shortens_retry_after(clock):
    b = make(clock, failure_threshold=1)
    await b.record_failure(RateLimited("x", retry_after=3600))
    until = clock.now() + timedelta(seconds=3600)
    await b.record_failure(SourceDown("in flight"))
    await b.record_failure(RateLimited("x", retry_after=10))
    assert (await b.status()).cooldown_until == until


async def test_longer_retry_after_in_flight_extends_cooldown(clock):
    b = make(clock, failure_threshold=1)
    await b.record_failure(SourceDown("x"))
    await b.record_failure(RateLimited("x", retry_after=900))
    s = await b.status()
    assert s.cooldown_until == clock.now() + timedelta(seconds=900)
    assert s.consecutive_failures == 1
    await b.record_failure(RateLimited("x", retry_after=10**9))
    assert (await b.status()).cooldown_until == clock.now() + timedelta(hours=6)


async def test_in_flight_success_does_not_close_an_active_cooldown(clock):
    b = make(clock, failure_threshold=1)
    started, release = asyncio.Event(), asyncio.Event()

    async def slow_ok():
        started.set()
        await release.wait()
        return "ok"

    async def limited():
        raise RateLimited("slow down", retry_after=3600)

    in_flight = asyncio.create_task(b.run(slow_ok))
    await started.wait()
    await fail(b, 1, limited, RateLimited)
    until = clock.now() + timedelta(seconds=3600)
    clock.advance(5)
    release.set()
    assert await in_flight == "ok"
    s = await b.status()
    assert (s.state, s.consecutive_failures, s.cooldown_until) == (
        SourceState.COOLING_DOWN,
        1,
        until,
    )
    assert s.last_success_at == clock.now()
    clock.advance(3594)
    with pytest.raises(SourceCoolingDown):
        await b.run(should_not_run)
    clock.advance(1)
    assert await b.run(ok) == "ok"
    assert (await b.status()).state is SourceState.OK


async def test_run_redacts_given_secrets_from_last_error(clock):
    b = make(clock)

    async def bug():
        raise ValueError("https://h/v1/KEY123/x")

    with pytest.raises(ValueError):
        await b.run(bug, secrets=("KEY123",))
    assert (await b.status()).last_error == "https://h/v1/<redacted>/x"


async def test_naive_datetimes_from_a_store_are_read_as_utc(clock):
    naive = (clock.now() + timedelta(seconds=60)).replace(tzinfo=None)
    store = InMemoryStatusStore()
    await store.save(SourceStatus("s", consecutive_failures=3, cooldown_until=naive))
    b = make(clock, store)
    with pytest.raises(SourceCoolingDown) as ei:
        await b.run(should_not_run)
    assert ei.value.until == clock.now() + timedelta(seconds=60)


def in_two_threads(main):
    errors = []

    def target():
        try:
            asyncio.run(main())
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=target) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert not any(thread.is_alive() for thread in threads)
    return errors


def test_threads_share_one_breaker_without_losing_counts():
    b = CircuitBreaker(
        "s", store=InMemoryStatusStore(), policy=BreakerPolicy(failure_threshold=10_000)
    )

    async def main():
        for _ in range(200):
            await fail(b, 1)

    assert in_two_threads(main) == []
    assert asyncio.run(b.status()).consecutive_failures == 400


def test_only_one_probe_across_threads(clock):
    b = make(clock)
    asyncio.run(fail(b, 3))
    clock.advance(61)
    refused = threading.Event()
    probes = []

    async def probe():
        probes.append(1)
        assert refused.wait(timeout=5)  # blocks only this thread's loop

    async def main():
        try:
            await b.run(probe)
        except SourceCoolingDown:
            refused.set()

    assert in_two_threads(main) == []
    assert len(probes) == 1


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
