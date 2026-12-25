"""MarketAux news over MockTransport."""

import logging
from datetime import datetime, timedelta, timezone

import pytest

from connectors.common.exceptions import BadData, RateLimited, SourceDown
from connectors.marketaux import (
    MarketauxArticle,
    MarketauxClient,
    MarketauxClientConfig,
    MarketauxEntity,
)
from connectors.marketaux.client import _build_http
from tests.market.common import (
    assert_key_hidden,
    fixture,
    make,
    serve,
    unreachable,
)

CONFIG = MarketauxClientConfig(api_token="KEY123")


def client(handler):
    return make(MarketauxClient, _build_http, CONFIG, "marketaux", handler)


async def test_marketaux_skips_incomplete_articles_and_keeps_raw_sentiment(caplog):
    mx, seen, _ = client(fixture("marketaux/news.json"))
    with caplog.at_level(logging.INFO):
        articles = await mx.get_news()
    assert articles == [
        MarketauxArticle(
            uuid="00000000-0000-0000-0000-000000000001",
            title="Apple ships a thing",
            description="A description.",
            snippet="A snippet.",
            url="https://news.example.invalid/apple",
            source="example.invalid",
            published_at=datetime(2026, 12, 23, 14, 30, tzinfo=timezone.utc),
            sentiment_score=6.5,
            entities=[
                MarketauxEntity(
                    symbol="AAPL",
                    name="Apple Inc.",
                    sentiment_score=0.82,
                    match_score=41.7,
                )
            ],
        )
    ]
    assert "skipped 1 " in caplog.text
    assert "no link" not in caplog.text and "KEY123" not in caplog.text
    assert seen[0].url.host == "api.marketaux.com"
    assert seen[0].url.path == "/v1/news/all"
    assert dict(seen[0].url.params) == {
        "api_token": "KEY123",
        "language": "en",
        "filter_entities": "true",
        "limit": "50",
    }


async def test_marketaux_optional_params():
    mx, seen, _ = client(serve({"data": []}))
    after = datetime(2026, 12, 23, 12, 30, 5, tzinfo=timezone(timedelta(hours=2)))
    assert (
        await mx.get_news(
            language="he",
            filter_entities=False,
            limit=3,
            symbols=["AAPL", "MSFT"],
            published_after=after,
        )
        == []
    )
    assert dict(seen[0].url.params) == {
        "api_token": "KEY123",
        "language": "he",
        "filter_entities": "false",
        "limit": "3",
        "symbols": "AAPL,MSFT",
        "published_after": "2026-12-23T10:30:05",
    }


@pytest.mark.parametrize("field", ["url", "title", "published_at"])
async def test_marketaux_each_required_field(field):
    article = {
        "title": "t",
        "url": "https://news.example.invalid/x",
        "published_at": "2026-12-23T15:00:00.000000Z",
    }
    mx, _, _ = client(serve({"data": [article, {**article, field: None}]}))
    assert len(await mx.get_news()) == 1


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"data": None},
        {"data": {}},
        {"data": ["x"]},
        {"data": [{"title": "t", "url": "u", "published_at": "yesterday"}]},
        [1],
    ],
)
async def test_marketaux_bad_shape_is_bad_data(body):
    mx, _, _ = client(serve(body))
    with pytest.raises(BadData):
        await mx.get_news()


async def test_marketaux_every_article_incomplete_is_bad_data_and_counted():
    # A field rename leaves every article without its url: not an empty news day.
    renamed = {"title": "t", "link": "https://news.example.invalid/x", "published_at": "x"}
    mx, seen, breaker = client(serve({"data": [renamed, renamed]}))
    with pytest.raises(BadData, match="no complete articles"):
        await mx.get_news()
    assert len(seen) == 1
    assert (await breaker.status()).consecutive_failures == 1


async def test_marketaux_empty_page_is_still_success():
    mx, _, _ = client(serve({"data": []}))
    assert await mx.get_news() == []


async def test_marketaux_402_rate_limited():
    mx, seen, _ = client(serve({"error": {"code": "usage_limit_reached"}}, status=402))
    with pytest.raises(RateLimited) as ei:
        await mx.get_news()
    assert ei.value.status == 402
    assert len(seen) == 3


async def test_marketaux_token_redacted():
    mx, _, _ = client(unreachable)
    with pytest.raises(SourceDown) as ei:
        await mx.get_news()
    assert_key_hidden(ei.value)
    assert "KEY123" not in repr(CONFIG)


def test_marketaux_config():
    assert CONFIG.requests_per_second == 1.0
