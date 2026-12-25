"""ExchangeRate-API connector: keyed v6 and keyless v4 over MockTransport."""

import logging

import httpx
import pytest

from connectors.common.exceptions import (
    AuthFailed,
    BadData,
    Blocked,
    NotFound,
    RateLimited,
    SourceDown,
)
from connectors.exchangerate.client import (
    ExchangeRateClient,
    ExchangeRateClientConfig,
    _build_http,
)
from tests.market.common import fixture, make, serve

KEYED = ExchangeRateClientConfig(api_key="KEY123")


def client(handler, config=KEYED):
    return make(ExchangeRateClient, _build_http, config, "exchangerate", handler)


async def test_exchangerate_v6_pair_and_quota():
    ex, seen, _ = client(fixture("exchangerate/v6_pair.json"))
    assert await ex.get_rate("USD", "ILS") == 3.61
    assert seen[0].url.host == "v6.exchangerate-api.com"
    assert seen[0].url.path == "/v6/KEY123/pair/USD/ILS"

    ex, _, _ = client(fixture("exchangerate/v6_error_quota.json"))
    with pytest.raises(RateLimited):
        await ex.get_rate("USD", "ILS")


@pytest.mark.parametrize(
    "error_type, expected",
    [
        ("invalid-key", AuthFailed),
        ("inactive-account", AuthFailed),
        ("unsupported-code", NotFound),
        ("malformed-request", BadData),
    ],
)
async def test_exchangerate_error_types(error_type, expected):
    ex, _, _ = client(serve({"result": "error", "error-type": error_type}))
    with pytest.raises(expected):
        await ex.get_rate("USD", "ILS")


async def test_exchangerate_key_in_path_redacted(caplog):
    caplog.set_level(logging.DEBUG)
    ex, _, _ = client(serve({}, status=500))
    with pytest.raises(SourceDown) as ei:
        await ex.get_rate("USD", "ILS")
    assert "KEY123" not in str(ei.value)
    assert "KEY123" not in caplog.text


async def test_exchangerate_keyless_v4():
    ex, seen, _ = client(fixture("exchangerate/v4_latest.json"), ExchangeRateClientConfig())
    assert await ex.get_rate("usd", "ils") == 3.62
    assert seen[0].url.host == "api.exchangerate-api.com"
    assert seen[0].url.path == "/v4/latest/USD"
    for _ in range(10):
        with pytest.raises(NotFound):
            await ex.get_rate("USD", "XXX")
    assert await ex.get_rate("USD", "EUR") == 0.92


@pytest.mark.parametrize("config", [KEYED, ExchangeRateClientConfig()])
async def test_exchangerate_bad_shape_is_bad_data(config):
    ex, _, _ = client(serve({"result": "success"}), config)
    with pytest.raises(BadData):
        await ex.get_rate("USD", "ILS")


def test_exchangerate_config():
    assert KEYED.requests_per_second == 1.0
    assert ExchangeRateClientConfig().api_key is None
    assert "KEY123" not in repr(KEYED)


@pytest.mark.parametrize(
    "status, error_type, expected",
    [
        (403, "invalid-key", AuthFailed),
        (403, "inactive-account", AuthFailed),
        (404, "unsupported-code", NotFound),
        (400, "malformed-request", BadData),
        (429, "quota-reached", RateLimited),
    ],
)
async def test_exchangerate_error_body_on_4xx(status, error_type, expected):
    body = {"result": "error", "error-type": error_type}
    ex, seen, _ = client(serve(body, status=status))
    with pytest.raises(expected):
        await ex.get_rate("USD", "ILS")
    assert len(seen) == 1


@pytest.mark.parametrize("status, expected", [(401, AuthFailed), (403, Blocked), (404, NotFound)])
async def test_exchangerate_4xx_without_error_body(status, expected):
    ex, _, _ = client(lambda request: httpx.Response(status, text="<html>no</html>"))
    with pytest.raises(expected) as ei:
        await ex.get_rate("USD", "ILS")
    assert "KEY123" not in str(ei.value)


async def test_exchangerate_quota_reaches_the_breaker_without_retry():
    ex, seen, breaker = client(fixture("exchangerate/v6_error_quota.json"))
    with pytest.raises(RateLimited) as ei:
        await ex.get_rate("USD", "ILS")
    assert ei.value.retry_after == 3600
    assert len(seen) == 1 and ex._http._sleep.calls == []
    status = await breaker.status()
    assert status.last_failure_class == "RateLimited"
    assert status.consecutive_failures == 1
