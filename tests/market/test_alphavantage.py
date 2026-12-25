"""Alpha Vantage connector: quote and top movers over MockTransport."""

import pytest

from connectors.alphavantage.client import (
    AlphaVantageClient,
    AlphaVantageClientConfig,
    _build_http,
)
from connectors.common.exceptions import (
    AuthFailed,
    BadData,
    NotFound,
    RateLimited,
    SourceCoolingDown,
    SourceDown,
)
from tests.market.common import (
    assert_key_hidden,
    fixture,
    make,
    serve,
    unreachable,
)

CONFIG = AlphaVantageClientConfig(api_key="KEY123")


def client(handler, **overrides):
    return make(AlphaVantageClient, _build_http, CONFIG, "alphavantage", handler, **overrides)


async def test_alphavantage_information_is_rate_limited_without_retry():
    av, seen, breaker = client(fixture("alphavantage/note_rate_limit.json"))
    with pytest.raises(RateLimited) as ei:
        await av.get_quote("IBM")
    assert ei.value.retry_after == 3600
    assert len(seen) == 1 and av._http._sleep.calls == []
    assert (await breaker.status()).last_failure_class == "RateLimited"


async def test_alphavantage_note_waits_a_minute():
    av, seen, _ = client(serve({"Note": "slow down, KEY123"}))
    with pytest.raises(RateLimited) as ei:
        await av.get_quote("IBM")
    assert ei.value.retry_after == 60
    assert len(seen) == 3 and av._http._sleep.calls[0] == 60
    assert "KEY123" not in str(ei.value)


async def test_alphavantage_note_reaches_the_breaker():
    av, seen, _ = client(fixture("alphavantage/note_rate_limit.json"))
    for _ in range(5):
        with pytest.raises(RateLimited):
            await av.get_top_movers()
    with pytest.raises(SourceCoolingDown):
        await av.get_top_movers()
    assert len(seen) == 1


@pytest.mark.parametrize(
    "message",
    ["the parameter apikey is invalid or missing.", "Invalid APIKEY KEY123"],
)
async def test_alphavantage_bad_key_is_auth_failed(message):
    av, _, breaker = client(serve({"Error Message": message}))
    with pytest.raises(AuthFailed) as ei:
        await av.get_quote("IBM")
    assert "KEY123" not in str(ei.value)
    assert (await breaker.status()).last_failure_class == "AuthFailed"


async def test_alphavantage_percent_strings_parsed():
    av, seen, _ = client(fixture("alphavantage/global_quote.json"))
    q = await av.get_quote("IBM")
    assert (q.symbol, q.price, q.change, q.change_percent) == ("IBM", 194.5, -2.4, -1.2189)
    assert seen[0].url.host == "www.alphavantage.co" and seen[0].url.path == "/query"
    assert dict(seen[0].url.params) == {
        "function": "GLOBAL_QUOTE",
        "symbol": "IBM",
        "apikey": "KEY123",
    }


async def test_alphavantage_top_movers():
    av, seen, _ = client(fixture("alphavantage/top_movers.json"))
    movers = await av.get_top_movers()
    up, down = movers.gainers[0], movers.losers[0]
    assert (up.symbol, up.price, up.change, up.change_percent, up.volume) == (
        "AAA",
        14.0,
        4.0,
        40.0,
        1000,
    )
    assert (down.symbol, down.change_percent, down.volume) == ("ZZZ", -25.0, 2500)
    assert dict(seen[0].url.params) == {"function": "TOP_GAINERS_LOSERS", "apikey": "KEY123"}


@pytest.mark.parametrize("body", [{"Error Message": "Invalid API call"}, {"Global Quote": {}}])
async def test_alphavantage_unknown_symbol_not_found(body):
    av, seen, _ = client(serve(body))
    for _ in range(10):
        with pytest.raises(NotFound):
            await av.get_quote("ZZZZ")
    assert len(seen) == 10


@pytest.mark.parametrize("body", [{}, [1], {"Global Quote": {"05. price": "n/a"}}])
async def test_alphavantage_bad_shape_is_bad_data(body):
    av, _, _ = client(serve(body))
    with pytest.raises(BadData):
        await av.get_quote("IBM")


async def test_alphavantage_key_never_in_error():
    av, _, _ = client(serve({}, status=500))
    with pytest.raises(SourceDown) as ei:
        await av.get_quote("IBM")
    assert "KEY123" not in str(ei.value)


def test_alphavantage_config():
    assert CONFIG.requests_per_second == 1 / 12
    assert "KEY123" not in repr(CONFIG)


async def test_alphavantage_key_hidden_in_transport_error():
    av, _, _ = client(unreachable)
    with pytest.raises(SourceDown) as ei:
        await av.get_quote("IBM")
    assert_key_hidden(ei.value)
