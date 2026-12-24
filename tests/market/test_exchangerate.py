"""ExchangeRate-API connector: keyed v6 and keyless v4 over MockTransport."""

import logging

import pytest

from connectors.common.exceptions import (
    AuthFailed,
    BadData,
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
