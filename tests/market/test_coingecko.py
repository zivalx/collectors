"""CoinGecko connector: simple prices over MockTransport."""

import pytest

from connectors.coingecko import COIN_IDS, coin_id
from connectors.coingecko.client import (
    CoinGeckoClient,
    CoinGeckoClientConfig,
    _build_http,
)
from connectors.common.exceptions import BadData, NotFound, RateLimited
from tests.market.common import fixture, make, serve


def client(handler):
    return make(CoinGeckoClient, _build_http, CoinGeckoClientConfig(), "coingecko", handler)


def prices(handler=None):
    return client(handler or fixture("coingecko/simple_price.json"))


async def test_coingecko_prices_skip_missing_price():
    cg, seen, _ = prices()
    p = await cg.get_prices(["bitcoin", "ethereum"])
    assert list(p) == ["bitcoin"] and p["bitcoin"].price == 97000.5
    assert p["bitcoin"].change_24h_pct == -1.23
    assert p["bitcoin"].volume_24h == 3.1e10
    url = seen[0].url
    assert url.host == "api.coingecko.com" and url.path == "/api/v3/simple/price"
    assert dict(url.params) == {
        "ids": "bitcoin,ethereum",
        "vs_currencies": "usd",
        "include_24hr_change": "true",
        "include_24hr_vol": "true",
    }


async def test_coingecko_get_price_optional_fields():
    cg, _, _ = prices(serve({"bitcoin": {"usd": 90000}}))
    p = await cg.get_price("bitcoin")
    assert p.price == 90000 and p.change_24h_pct is None and p.volume_24h is None


async def test_coingecko_vs_currency_selects_fields():
    cg, seen, _ = prices(serve({"bitcoin": {"eur": 90000, "eur_24h_change": 2}}))
    p = await cg.get_prices(["bitcoin"], "EUR")
    assert p["bitcoin"].price == 90000 and p["bitcoin"].change_24h_pct == 2
    assert seen[0].url.params["vs_currencies"] == "eur"


async def test_coingecko_no_ids_sends_nothing():
    cg, seen, _ = prices()
    assert await cg.get_prices([]) == {} and seen == []


async def test_coingecko_missing_coin_not_found():
    cg, seen, _ = prices(serve({}))
    for _ in range(10):
        with pytest.raises(NotFound):
            await cg.get_price("nope")
    assert len(seen) == 10  # an unknown coin never cools the source down


async def test_coingecko_bad_shape_is_bad_data():
    cg, _, _ = prices(serve([1, 2]))
    with pytest.raises(BadData):
        await cg.get_prices(["bitcoin"])


def test_coingecko_coin_ids():
    assert len(COIN_IDS) == 15
    assert coin_id("btc") == "bitcoin" and coin_id("AVAX") == "avalanche-2"
    assert coin_id("Unknown") == "unknown"


def test_coingecko_config_defaults():
    config = CoinGeckoClientConfig()
    assert (config.requests_per_second, config.timeout) == (0.5, 10)


async def test_coingecko_owns_only_its_own_http():
    async with CoinGeckoClient() as own:
        pass
    assert own._http._client.is_closed
    cg, _, _ = prices()
    await cg.aclose()
    assert not cg._http._client.is_closed


@pytest.mark.parametrize("code, expected", [(429, RateLimited), (10005, BadData)])
async def test_coingecko_error_status_in_a_200(code, expected):
    cg, _, breaker = prices(serve({"status": {"error_code": code, "error_message": "x"}}))
    with pytest.raises(expected):
        await cg.get_prices(["bitcoin"])
    assert (await breaker.status()).last_failure_class == expected.__name__


async def test_coingecko_status_coin_is_a_price():
    cg, _, _ = prices(serve({"status": {"usd": 0.02}}))
    assert (await cg.get_price("status")).price == 0.02
