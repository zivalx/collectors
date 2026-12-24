"""Polygon connector: previous close, snapshot and movers over MockTransport."""

from datetime import datetime, timezone

import httpx
import pytest

from connectors.common.exceptions import (
    AuthFailed,
    BadData,
    Blocked,
    InvalidConfigError,
    NotFound,
    SourceDown,
)
from connectors.polygon.client import PolygonClient, PolygonClientConfig, _build_http
from tests.market.common import (
    assert_key_hidden,
    fixture,
    make,
    serve,
    unreachable,
)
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


async def test_polygon_delayed_status_is_data():
    # Lower plans answer "DELAYED" with valid results.
    def delayed(name):
        return serve({**fixture_json(f"polygon/{name}.json"), "status": "DELAYED"})

    pg, _, _ = client(delayed("prev"))
    assert (await pg.get_previous_close("AAPL")).close == 1.5
    pg, _, _ = client(delayed("snapshot"))
    assert (await pg.get_snapshot("AAPL")).symbol == "AAPL"
    pg, _, _ = client(delayed("gainers"))
    assert [m.symbol for m in await pg.get_movers("gainers")] == ["AAA", "BBB"]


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


async def test_polygon_key_hidden_in_transport_error():
    pg, _, _ = client(unreachable)
    with pytest.raises(SourceDown) as ei:
        await pg.get_previous_close("AAPL")
    assert_key_hidden(ei.value)


@pytest.mark.parametrize(
    "method, argument, endpoint",
    [("get_snapshot", "AAPL", "snapshot"), ("get_movers", "gainers", "movers")],
)
async def test_polygon_plan_restriction_does_not_cool_down(method, argument, endpoint):
    def handler(request):
        if "/snapshot/" in request.url.path:
            return httpx.Response(403, json={"status": "NOT_AUTHORIZED"})
        return httpx.Response(200, json=fixture_json("polygon/prev.json"))

    pg, seen, _ = client(handler)
    for _ in range(6):
        with pytest.raises(AuthFailed) as ei:
            await getattr(pg, method)(argument)
        assert str(ei.value) == f"polygon: plan does not include {endpoint}"
    assert (await pg.get_previous_close("AAPL")).close == 1.5
    assert len(seen) == 7


async def test_polygon_previous_close_403_is_still_blocked():
    pg, _, _ = client(serve({}, status=403))
    with pytest.raises(Blocked):
        await pg.get_previous_close("AAPL")
