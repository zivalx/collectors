"""Finnhub connector: quotes over MockTransport."""

from datetime import datetime, timezone

import pytest

from connectors.common.exceptions import BadData, NotFound, SourceDown
from connectors.finnhub.client import FinnhubClient, FinnhubClientConfig, _build_http
from tests.market.common import (
    assert_key_hidden,
    fixture,
    make,
    serve,
    unreachable,
)

CONFIG = FinnhubClientConfig(api_key="KEY123")


def client(handler):
    return make(FinnhubClient, _build_http, CONFIG, "finnhub", handler)


async def test_finnhub_quote():
    fh, seen, _ = client(fixture("finnhub/quote.json"))
    q = await fh.get_quote("AAPL")
    assert (q.symbol, q.price, q.change, q.change_percent) == ("AAPL", 194.5, 4.5, 2.3684)
    assert (q.high, q.low, q.open, q.previous_close) == (195.0, 189.0, 190.0, 190.0)
    assert q.timestamp == datetime(2025, 12, 24, tzinfo=timezone.utc)
    assert seen[0].url.host == "finnhub.io" and seen[0].url.path == "/api/v1/quote"
    assert dict(seen[0].url.params) == {"symbol": "AAPL", "token": "KEY123"}


async def test_finnhub_zero_quote_not_found():
    fh, seen, _ = client(fixture("finnhub/quote_unknown.json"))
    for _ in range(10):
        with pytest.raises(NotFound):
            await fh.get_quote("ZZZZ")
    assert len(seen) == 10


async def test_finnhub_missing_price_not_found():
    fh, _, _ = client(serve({}))
    with pytest.raises(NotFound):
        await fh.get_quote("ZZZZ")


async def test_finnhub_bad_shape_is_bad_data():
    fh, _, _ = client(serve([1]))
    with pytest.raises(BadData):
        await fh.get_quote("AAPL")


async def test_finnhub_key_never_in_error():
    fh, _, _ = client(serve({}, status=500))
    with pytest.raises(SourceDown) as ei:
        await fh.get_quote("AAPL")
    assert "KEY123" not in str(ei.value)


def test_finnhub_config():
    assert CONFIG.requests_per_second == 1.0
    assert "KEY123" not in repr(CONFIG)


async def test_finnhub_key_hidden_in_transport_error():
    fh, _, _ = client(unreachable)
    with pytest.raises(SourceDown) as ei:
        await fh.get_quote("AAPL")
    assert_key_hidden(ei.value)
