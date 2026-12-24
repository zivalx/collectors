"""with_retry retries only errors a retry can fix."""

import asyncio

import httpx
import pytest

from connectors.common.exceptions import Blocked, RateLimited, SourceDown
from connectors.common.http import with_retry


def flaky(errors):
    """A decorated function that raises `errors` in turn, then returns."""
    calls = []
    queue = list(errors)

    @with_retry(max_attempts=3, min_wait=0, max_wait=0)
    async def fn():
        calls.append(1)
        if queue:
            raise queue.pop(0)
        return "ok"

    return fn, calls


@pytest.mark.parametrize(
    "error",
    [SourceDown("x"), RateLimited("x"), httpx.ConnectError("x"), asyncio.TimeoutError()],
)
async def test_with_retry_retries_retryable(error):
    fn, calls = flaky([error, error])
    assert await fn() == "ok" and len(calls) == 3


@pytest.mark.parametrize(
    "error",
    [
        Blocked("x"),
        httpx.HTTPStatusError(
            "x",
            request=httpx.Request("GET", "https://h"),
            response=httpx.Response(404),
        ),
    ],
)
async def test_with_retry_does_not_retry_others(error):
    fn, calls = flaky([error])
    with pytest.raises(type(error)):
        await fn()
    assert len(calls) == 1


async def test_with_retry_reraises_the_last_error():
    errors = [SourceDown("1"), SourceDown("2"), SourceDown("3")]
    fn, calls = flaky(errors)
    with pytest.raises(SourceDown) as ei:
        await fn()
    assert ei.value is errors[2] and len(calls) == 3
