"""Polygon connector: previous close, snapshot and movers over MockTransport."""

from datetime import datetime, timezone

import pytest

from connectors.common.exceptions import (
    BadData,
    InvalidConfigError,
    NotFound,
    SourceDown,
)
from connectors.polygon.client import PolygonClient, PolygonClientConfig, _build_http
from tests.market.common import fixture, make, serve
from tests.support import fixture_json

CONFIG = PolygonClientConfig(api_key="KEY123")
NOON = datetime(2025, 12, 24, tzinfo=timezone.utc)


def client(handler):
    return make(PolygonClient, _build_http, CONFIG, "polygon", handler)


async def test_polygon_prev_close_and_empty_not_found():
    pg, seen, _ = client(fixture("polygon/prev.json"))
    agg = await pg.get_previous_close("AAPL")
    assert (agg.symbol, agg.open, agg.high, agg.low, agg.close) == ("AAPL", 1, 2, 0.5, 1.5)
    assert agg.volume == 100 and agg.timestamp == NOON
    assert seen[0].url.host == "api.polygon.io"
    assert seen[0].url.path == "/v2/aggs/ticker/AAPL/prev"
    assert dict(seen[0].url.params) == {"apiKey": "KEY123"}

    pg, seen, _ = client(fixture("polygon/prev_empty.json"))
    for _ in range(10):
        with pytest.raises(NotFound):
            await pg.get_previous_close("ZZZZ")
    assert len(seen) == 10


async def test_polygon_status_not_ok_is_not_found():
    body = {**fixture_json("polygon/prev.json"), "status": "ERROR"}
    pg, _, _ = client(serve(body))
    with pytest.raises(NotFound):
        await pg.get_previous_close("AAPL")
    with pytest.raises(NotFound):
        await pg.get_snapshot("AAPL")
    with pytest.raises(NotFound):
        await pg.get_movers("gainers")


async def test_polygon_snapshot():
    pg, seen, _ = client(fixture("polygon/snapshot.json"))
    snap = await pg.get_snapshot("AAPL")
    assert snap.symbol == "AAPL" and snap.day.close == 194.5
    assert snap.prev_day.close == 190.0 and snap.day.volume == 5000000
    assert snap.updated == NOON
    assert seen[0].url.path == "/v2/snapshot/locale/us/markets/stocks/tickers/AAPL"


async def test_polygon_movers():
    pg, seen, _ = client(fixture("polygon/gainers.json"))
    movers = await pg.get_movers("gainers")
    assert [m.symbol for m in movers] == ["AAA", "BBB"]
    assert movers[1].updated is None and movers[1].prev_day.open is None
    assert seen[0].url.path == "/v2/snapshot/locale/us/markets/stocks/gainers"


async def test_polygon_movers_direction_is_checked():
    pg, seen, _ = client(fixture("polygon/gainers.json"))
    with pytest.raises(InvalidConfigError):
        await pg.get_movers("sideways")
    assert seen == []


async def test_polygon_bad_shape_is_bad_data():
    pg, _, _ = client(serve({"status": "OK", "results": [{"o": 1}]}))
    with pytest.raises(BadData):
        await pg.get_previous_close("AAPL")


async def test_polygon_key_never_in_error():
    pg, _, _ = client(serve({}, status=500))
    with pytest.raises(SourceDown) as ei:
        await pg.get_previous_close("AAPL")
    assert "KEY123" not in str(ei.value)
    assert ei.value.__cause__ is None


def test_polygon_config():
    assert CONFIG.requests_per_second == 5 / 60
    assert "KEY123" not in repr(CONFIG)
