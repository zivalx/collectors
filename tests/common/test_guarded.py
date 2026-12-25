import traceback

import pytest

from connectors.common import guard
from connectors.common.breaker import BreakerPolicy
from connectors.common.exceptions import RateLimited, SourceCoolingDown, SourceDown
from connectors.common.guard import guarded
from connectors.common.status import InMemoryStatusStore
from tests.support import FakeClock


class YFRateLimitError(Exception):
    pass


async def raises_yf_rate_limit():
    raise YFRateLimitError("Too Many Requests")


async def raises_type_error():
    raise TypeError("a bug")


async def test_guarded_returns_result():
    async def call():
        return 5

    assert await guarded("yf", call) == 5


async def test_guarded_maps_foreign_errors_and_trips():
    clock = FakeClock()
    guard.configure(
        store=InMemoryStatusStore(),
        policy=BreakerPolicy(failure_threshold=1),
        now=clock.now,
    )

    async def call():
        raise ConnectionError("reset")

    with pytest.raises(SourceDown):
        await guarded("yf", call)
    with pytest.raises(SourceCoolingDown):
        await guarded("yf", call)


async def test_guarded_custom_classify():
    with pytest.raises(RateLimited):
        await guarded("yf", raises_yf_rate_limit, classify=lambda e: RateLimited(str(e)))
    status = await guard.breaker_for("yf").status()
    assert (status.last_failure_class, status.consecutive_failures) == ("RateLimited", 1)


async def test_guarded_does_not_reclassify_source_errors():
    async def call():
        raise SourceDown("x")

    with pytest.raises(SourceDown):
        await guarded("yf", call, classify=lambda e: RateLimited(str(e)))


async def test_guarded_mapped_error_hides_secret_context():
    async def call():
        raise ConnectionError("https://h/v1/KEY123/x")

    with pytest.raises(SourceDown) as ei:
        await guarded("fx", call, secrets=("KEY123",))
    printed = "".join(
        traceback.format_exception(type(ei.value), ei.value, ei.value.__traceback__)
    )
    assert "KEY123" not in str(ei.value)
    assert ei.value.__suppress_context__ and "ConnectionError" not in printed


async def test_guarded_secrets_reach_last_error_of_unmapped_exception():
    async def call():
        raise ValueError("https://h/v1/KEY123/x")

    with pytest.raises(ValueError):
        await guarded("fx", call, secrets=("KEY123",))
    status = await guard.breaker_for("fx").status()
    assert status.last_error == "https://h/v1/<redacted>/x"


@pytest.mark.parametrize("message_of", [str, lambda e: e])
async def test_guarded_redacts_classified_error(message_of):
    async def call():
        raise ValueError("https://h/v1/KEY123/x")

    with pytest.raises(RateLimited) as ei:
        await guarded(
            "fx",
            call,
            classify=lambda e: RateLimited(message_of(e), retry_after=5),
            secrets=("KEY123",),
        )
    assert str(ei.value) == "https://h/v1/<redacted>/x" and ei.value.retry_after == 5
    status = await guard.breaker_for("fx").status()
    assert status.last_error == "https://h/v1/<redacted>/x"


async def test_guarded_reraises_unmapped_bug():
    with pytest.raises(TypeError):
        await guarded("yf", raises_type_error)
    status = await guard.breaker_for("yf").status()
    assert (status.last_failure_class, status.consecutive_failures) == ("TypeError", 0)
