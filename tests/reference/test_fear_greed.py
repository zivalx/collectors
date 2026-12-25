"""Fear & Greed connectors (CNN, alternative.me) over MockTransport."""

import httpx
import pytest

from connectors.common.exceptions import BadData, Blocked, SourceDown
from connectors.fear_greed import (
    AlternativeMeClient,
    AlternativeMeConfig,
    CnnFearGreedClient,
    CnnFearGreedConfig,
    FearGreedReading,
)
from connectors.fear_greed import alternative_me as alternative_module
from connectors.fear_greed import cnn as cnn_module
from tests.market.common import fixture, make, serve


def cnn_client(handler):
    return make(
        CnnFearGreedClient,
        cnn_module._build_http,
        CnnFearGreedConfig(),
        "cnn_fear_greed",
        handler,
    )


def alternative_client(handler):
    return make(
        AlternativeMeClient,
        alternative_module._build_http,
        AlternativeMeConfig(),
        "alternative_me",
        handler,
    )


async def test_cnn_parse_and_browser_headers():
    cnn, seen, _ = cnn_client(fixture("fear_greed/cnn.json"))
    r = await cnn.get_index()
    assert (r.value, r.rating, r.change) == (41.2, "fear", -2.8)
    assert r.previous_value == 44.0
    assert seen[0].headers["Referer"].startswith("https://www.cnn.com")
    assert seen[0].headers["Origin"] == "https://www.cnn.com"
    assert "Chrome/124" in seen[0].headers["User-Agent"]
    assert str(seen[0].url) == (
        "https://production.dataviz.cnn.io/index/fearandgreed/graphdata"
    )


async def test_cnn_without_previous_close_or_rating():
    cnn, _, _ = cnn_client(serve({"fear_and_greed": {"score": 61.239}}))
    r = await cnn.get_index()
    assert r == FearGreedReading(
        value=61.24, rating=None, previous_value=None, change=None
    )


async def test_cnn_418_is_blocked():
    cnn, seen, _ = cnn_client(lambda request: httpx.Response(418, text="no"))
    with pytest.raises(Blocked) as ei:
        await cnn.get_index()
    assert ei.value.status == 418
    assert len(seen) == 1


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"fear_and_greed": {"rating": "Fear"}},
        {"fear_and_greed": {"score": None}},
        {"fear_and_greed": {"score": "n/a"}},
        {"fear_and_greed": {"score": "nan"}},
        {"fear_and_greed": {"score": 40, "rating": 7}},
        [1],
    ],
)
async def test_cnn_missing_score_bad_data(body):
    cnn, seen, _ = cnn_client(serve(body))
    with pytest.raises(BadData):
        await cnn.get_index()
    assert len(seen) == 1


async def test_alternative_me_change_from_two_entries():
    client, seen, _ = alternative_client(fixture("fear_greed/alternative_me.json"))
    r = await client.get_index()
    assert r == FearGreedReading(
        value=25.0, rating="extreme_fear", previous_value=31.0, change=-6.0
    )
    assert seen[0].url.host == "api.alternative.me"
    assert seen[0].url.path == "/fng/"
    assert dict(seen[0].url.params) == {"limit": "2"}


async def test_alternative_me_single_entry_has_no_change():
    client, _, _ = alternative_client(serve({"data": [{"value": "50"}]}))
    r = await client.get_index()
    assert (r.value, r.rating, r.previous_value, r.change) == (50.0, None, None, None)


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"data": []},
        {"data": None},
        {"data": [{"value": "high"}]},
        {"data": [{}]},
        {"data": [{"value": "50"}, {"value": "high"}]},
    ],
)
async def test_alternative_me_bad_data(body):
    client, _, _ = alternative_client(serve(body))
    with pytest.raises(BadData):
        await client.get_index()


async def test_bad_payloads_cool_the_source_down():
    client, _, breaker = alternative_client(serve({"data": []}))
    for _ in range(20):
        with pytest.raises(Exception):
            await client.get_index()
    assert (await breaker.status()).state != "ok"


async def test_default_client_is_owned_and_closed():
    async with CnnFearGreedClient() as cnn:
        pass
    assert cnn._http._client.is_closed
    async with AlternativeMeClient() as other:
        pass
    assert other._http._client.is_closed


async def test_server_error_is_source_down():
    client, _, _ = alternative_client(serve({}, status=500))
    with pytest.raises(SourceDown):
        await client.get_index()
