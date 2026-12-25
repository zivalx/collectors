"""The older connectors retry through SourceClient and raise the shared errors."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from connectors.common.exceptions import (
    AuthFailed,
    BadData,
    Blocked,
    DataFetchError,
    NotFound,
    RateLimited,
    SourceDown,
)
from connectors.common.pacing import HostPacer
from connectors.gnews import GNewsClientConfig, GNewsCollector, GNewsCollectSpec
from connectors.gnews import client as gnews_client
from connectors.polymarket import clob_client, gamma_client
from connectors.polymarket.collector import PolymarketCollector
from connectors.polymarket.models import MarketCollectSpec, PolymarketClientConfig
from connectors.pytrends import client as pytrends_client
from connectors.pytrends.models import PyTrendsClientConfig
from connectors.reddit import client as reddit_client
from connectors.reddit.models import RedditClientConfig
from connectors.telegram import client as telegram_client
from connectors.telegram.models import TelegramClientConfig
from connectors.twitter import client as twitter_client
from connectors.twitter.collector import TwitterCollector
from connectors.twitter.models import TwitterClientConfig, TwitterCollectSpec
from connectors.youtube.client import YouTubeClient
from connectors.youtube.models import YouTubeClientConfig
from connectors.youtube.utils import classify_ytdlp_error
from tests.support import FakeClock, RecordingSleep, mock_transport

SAMPLE_MARKET = {"id": "12345", "question": "Will BTC hit 100k?"}
GNEWS_CONFIG = GNewsClientConfig(api_key="KEY123")
TWITTER_CONFIG = TwitterClientConfig(bearer_token="TOKEN123")


def serve(*responses):
    """A handler answering with `responses` in turn, the last one repeating."""
    seen = []

    def handler(request):
        seen.append(request)
        status, kwargs = responses[min(len(seen), len(responses)) - 1]
        return httpx.Response(status, **kwargs)

    return handler, seen


def doubles(handler, clock=None):
    clock = clock or FakeClock()
    sleep = RecordingSleep(clock)
    return {
        "transport": mock_transport(handler),
        "sleep": sleep,
        "rng": lambda: 0.0,
        "clock_epoch": clock.epoch,
        "pacer": HostPacer(clock=clock.monotonic),
    }


def gamma(*responses):
    handler, seen = serve(*responses)
    config = PolymarketClientConfig()
    http = gamma_client._build_http(config, **doubles(handler))
    return gamma_client.GammaClient(config, http=http), seen


def clob(*responses):
    handler, seen = serve(*responses)
    config = PolymarketClientConfig()
    http = clob_client._build_http(config, **doubles(handler))
    return clob_client.CLOBClient(config, http=http), seen


def gnews_http(*responses):
    handler, seen = serve(*responses)
    return gnews_client._build_http(GNEWS_CONFIG, **doubles(handler)), seen


def twitter_http(*responses, clock=None):
    handler, seen = serve(*responses)
    overrides = doubles(handler, clock)
    return twitter_client._build_http(TWITTER_CONFIG, **overrides), seen, overrides["sleep"]


async def test_polymarket_gamma_retries_500_then_succeeds():
    g, seen = gamma((500, {}), (200, {"json": [SAMPLE_MARKET]}))
    markets = await g.get_markets()
    assert len(seen) == 2 and markets[0]["id"] == "12345"


async def test_polymarket_clob_retries_500_then_succeeds():
    c, seen = clob((500, {}), (200, {"json": {"price": "0.5"}}))
    assert await c.get_price("t") == {"price": "0.5"}
    assert len(seen) == 2


async def test_polymarket_404_not_found_no_retry():
    g, seen = gamma((404, {}))
    with pytest.raises(NotFound):
        await g.get_event("nope")
    assert len(seen) == 1


@pytest.mark.parametrize("body", [{"errors": ["boom"]}, "text", 3])
async def test_polymarket_bad_bodies_are_bad_data(body):
    g, _ = gamma((200, {"json": body}))
    for call in (g.get_markets(), g.get_events(), g.get_event("1"), g.search("x")):
        with pytest.raises(BadData):
            await call
    c, _ = clob((200, {"json": body}))
    with pytest.raises(BadData):
        await c.get_book("t")


async def test_polymarket_collector_passes_http_down_and_keeps_shape():
    g, seen = gamma((200, {"json": [SAMPLE_MARKET]}))
    collector = PolymarketCollector(PolymarketClientConfig(), http=g._http)
    result = await collector.fetch_markets(MarketCollectSpec())
    assert result.status == "success" and result.markets[0].id == "12345"
    # An injected client belongs to the caller: the collector leaves it open.
    again = await collector.fetch_markets(MarketCollectSpec())
    assert again.status == "success" and len(seen) == 2


@pytest.mark.parametrize(
    "module, cls, config",
    [
        (gamma_client, "GammaClient", PolymarketClientConfig()),
        (clob_client, "CLOBClient", PolymarketClientConfig()),
        (gnews_client, "GNewsClient", GNEWS_CONFIG),
        (twitter_client, "TwitterClient", TWITTER_CONFIG),
    ],
)
async def test_client_closes_only_what_it_built(module, cls, config):
    injected = AsyncMock()
    async with getattr(module, cls)(config, http=injected):
        pass
    injected.aclose.assert_not_awaited()

    built = AsyncMock()
    with patch.object(module, "_build_http", return_value=built):
        async with getattr(module, cls)(config) as client:
            if hasattr(client, "_get_http"):
                client._get_http()
    built.aclose.assert_awaited_once()


async def test_gnews_403_is_rate_limited():
    # The daily quota: raised at once with a long wait, no retries burnt.
    http, seen = gnews_http((403, {"json": {"errors": ["quota"]}}))
    with pytest.raises(RateLimited) as caught:
        await gnews_client.GNewsClient(GNEWS_CONFIG, http=http).search("q")
    assert len(seen) == 1
    assert (caught.value.retry_after, caught.value.status) == (3600, 403)


async def test_gnews_401_auth_failed_and_key_redacted():
    http, seen = gnews_http((401, {}))
    with pytest.raises(AuthFailed) as caught:
        await gnews_client.GNewsClient(GNEWS_CONFIG, http=http).search("q")
    assert len(seen) == 1
    assert "KEY123" not in str(caught.value)
    assert caught.value.__cause__ is None


async def test_gnews_error_body_is_bad_data_and_key_redacted():
    http, _ = gnews_http((200, {"json": {"errors": ["bad key KEY123"]}}))
    with pytest.raises(BadData) as caught:
        await gnews_client.GNewsClient(GNEWS_CONFIG, http=http).search("q")
    assert "KEY123" not in str(caught.value)


async def test_gnews_collector_invalid_key_fails_gracefully():
    http, _ = gnews_http((401, {}))
    r = await GNewsCollector(GNEWS_CONFIG, http=http).fetch(GNewsCollectSpec(query="test"))
    assert r.status == "failed" and "KEY123" not in r.error


async def test_twitter_429_epoch_reset_honoured():
    clock = FakeClock()
    reset = str(int(clock.epoch()) + 30)
    http, seen, sleep = twitter_http(
        (429, {"headers": {"x-rate-limit-reset": reset}}),
        (200, {"json": {"data": []}}),
        clock=clock,
    )
    client = twitter_client.TwitterClient(TWITTER_CONFIG, http=http)
    assert await client.search_recent("q") == {"data": []}
    assert sleep.calls[0] == 30.0
    assert seen[0].headers["authorization"] == "Bearer TOKEN123"


async def test_twitter_errors_body_is_bad_data_and_401_auth_failed():
    http, _, _ = twitter_http((200, {"json": {"errors": [{"detail": "TOKEN123"}]}}))
    with pytest.raises(BadData) as caught:
        await twitter_client.TwitterClient(TWITTER_CONFIG, http=http).search_recent("q")
    assert "TOKEN123" not in str(caught.value)

    http, seen, _ = twitter_http((401, {}))
    with pytest.raises(AuthFailed):
        await TwitterCollector(TWITTER_CONFIG, http=http).fetch(TwitterCollectSpec(query="q"))
    assert len(seen) == 1


@pytest.mark.parametrize(
    "message, expected",
    [
        ("HTTP Error 429: Too Many Requests", RateLimited),
        ("Sign in to confirm you're not a bot", Blocked),
        ("Video unavailable", NotFound),
        ("Private video. Sign in if you've been granted access", NotFound),
        ("something else", DataFetchError),
    ],
)
def test_classify_ytdlp_errors(message, expected):
    error = classify_ytdlp_error(Exception(message))
    assert type(error) is expected
    assert message in str(error)


@pytest.mark.parametrize(
    "message, expected, attempts",
    [("HTTP Error 429: Too Many Requests", RateLimited, 3), ("Video unavailable", NotFound, 1)],
)
async def test_youtube_metadata_retries_only_rate_limits(message, expected, attempts):
    client = YouTubeClient(YouTubeClientConfig(whisper_model=""))
    ydl = MagicMock()
    extract = ydl.__enter__.return_value.extract_info
    extract.side_effect = Exception(message)
    with patch("connectors.youtube.client.yt_dlp.YoutubeDL", return_value=ydl), \
         patch.object(YouTubeClient.get_video_metadata.retry, "sleep", AsyncMock()):
        with pytest.raises(expected, match="Error getting metadata for"):
            await client.get_video_metadata("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    assert extract.call_count == attempts


async def test_youtube_channel_errors_are_classified():
    client = YouTubeClient(YouTubeClientConfig(whisper_model=""))
    with patch("connectors.youtube.client.yt_dlp.YoutubeDL",
               side_effect=Exception("Sign in to confirm you're not a bot")):
        with pytest.raises(Blocked, match="Error fetching channel @x"):
            await client.get_channel_videos("@x")


@pytest.mark.parametrize(
    "message, expected, attempts",
    [("HTTP Error 429: Too Many Requests", RateLimited, 3), ("Video unavailable", NotFound, 1)],
)
async def test_youtube_channel_videos_retries_rate_limits(message, expected, attempts):
    client = YouTubeClient(YouTubeClientConfig(whisper_model=""))
    ydl = MagicMock()
    extract = ydl.__enter__.return_value.extract_info
    extract.side_effect = Exception(message)
    with patch("connectors.youtube.client.yt_dlp.YoutubeDL", return_value=ydl), \
         patch.object(YouTubeClient.get_channel_videos.retry, "sleep", AsyncMock()):
        with pytest.raises(expected, match="Error fetching channel @x"):
            await client.get_channel_videos("@x")
    assert extract.call_count == attempts


def test_youtube_apply_cookies_is_not_retried():
    assert not hasattr(YouTubeClient._apply_cookies, "retry")


def fake(name, message="boom", **attrs):
    error = type(name, (Exception,), {})(message)
    for key, value in attrs.items():
        setattr(error, key, value)
    return error


def test_telegram_flood_wait_maps_to_rate_limited():
    mapped = telegram_client._classify(fake("FloodWaitError", "wait", seconds=30))
    assert isinstance(mapped, RateLimited) and mapped.retry_after == 30


@pytest.mark.parametrize(
    "name, expected",
    [
        ("ChannelPrivateError", Blocked),
        ("UsernameNotOccupiedError", NotFound),
        ("UsernameInvalidError", NotFound),
        ("AuthKeyUnregisteredError", AuthFailed),
        ("SomethingElse", DataFetchError),
    ],
)
def test_telegram_mapping(name, expected):
    mapped = telegram_client._classify(fake(name))
    assert type(mapped) is expected and "boom" in str(mapped)


@pytest.mark.parametrize(
    "error, expected",
    [
        (fake("TooManyRequests"), RateLimited),
        (fake("Forbidden"), Blocked),
        (fake("NotFound"), NotFound),
        (fake("Redirect"), NotFound),
        (fake("ServerError"), SourceDown),
        (fake("OAuthException"), AuthFailed),
        (fake("ResponseException", response=SimpleNamespace(status=401)), AuthFailed),
        (fake("ResponseException", response=SimpleNamespace(status=400)), DataFetchError),
        (fake("SomethingElse"), DataFetchError),
    ],
)
def test_asyncpraw_mapping(error, expected):
    assert type(reddit_client._classify(error)) is expected


def test_asyncpraw_subclass_of_response_exception_with_401_is_auth_failed():
    base = type("ResponseException", (Exception,), {})
    error = type("InvalidToken", (base,), {})("expired")
    error.response = SimpleNamespace(status=401)
    assert type(reddit_client._classify(error)) is AuthFailed


def test_pytrends_mapping_and_redaction():
    assert type(pytrends_client._classify(fake("TooManyRequestsError"))) is RateLimited
    mapped = pytrends_client._classify(fake("Other", "GET https://x.test/a?token=KEY123"))
    assert type(mapped) is DataFetchError and "KEY123" not in str(mapped)


async def test_telegram_fetch_raises_the_mapped_error():
    with patch.object(telegram_client, "TelethonClient") as telethon:
        telethon.return_value.get_entity = AsyncMock(
            side_effect=fake("FloodWaitError", "wait TOKEN123", seconds=7)
        )
        client = telegram_client.TelegramClient(
            TelegramClientConfig(api_id="1", api_hash="TOKEN123")
        )
        with pytest.raises(RateLimited, match="Error fetching from channel c") as caught:
            await client.fetch_messages("c")
    assert caught.value.retry_after == 7
    assert "TOKEN123" not in str(caught.value)


async def test_reddit_fetch_raises_the_mapped_error():
    client = reddit_client.RedditClient(
        RedditClientConfig(client_id="id", client_secret="TOKEN123", user_agent="t")
    )
    client._reddit = SimpleNamespace(subreddit=AsyncMock(side_effect=fake("Forbidden")))
    with pytest.raises(Blocked, match="Error fetching from r/python"):
        await client.fetch_submissions("python")


async def test_pytrends_fetch_raises_the_mapped_error():
    client = pytrends_client.PyTrendsClient(PyTrendsClientConfig())
    with patch.object(client, "_get_pytrends", side_effect=fake("TooManyRequestsError")):
        with pytest.raises(RateLimited, match="Error fetching interest over time"):
            await client.get_interest_over_time(["a"])


def subclass(base_name, name, message="boom", **attrs):
    """An exception named `name` whose base class is named `base_name`."""
    base = type(base_name, (Exception,), {})
    error = type(name, (base,), {})(message)
    for key, value in attrs.items():
        setattr(error, key, value)
    return error


@pytest.mark.parametrize(
    "error",
    [ConnectionError("GET https://x.test/a?token=KEY123"), TimeoutError("slow"), asyncio.TimeoutError(), OSError("x")],
)
@pytest.mark.parametrize(
    "classify",
    [
        telegram_client._classify,
        reddit_client._classify,
        pytrends_client._classify,
        classify_ytdlp_error,
    ],
)
def test_sdk_network_errors_are_source_down(classify, error):
    mapped = classify(error)
    assert type(mapped) is SourceDown and "KEY123" not in str(mapped)


@pytest.mark.parametrize("name", ["FloodPremiumWaitError", "SlowModeWaitError", "FloodTestPhoneWaitError"])
def test_telegram_flood_family_is_rate_limited_with_seconds(name):
    mapped = telegram_client._classify(subclass("FloodError", name, "wait", seconds=12))
    assert isinstance(mapped, RateLimited) and mapped.retry_after == 12


@pytest.mark.parametrize(
    "base, expected",
    [
        ("UnauthorizedError", AuthFailed),
        ("ForbiddenError", Blocked),
        ("ServerError", SourceDown),
        ("TimedOutError", SourceDown),
    ],
)
def test_telegram_rpc_base_classes(base, expected):
    assert type(telegram_client._classify(subclass(base, "NewError"))) is expected


def test_telegram_unknown_username_value_error_is_not_found():
    # Telethon's get_entity: raise ValueError(...) from UsernameNotOccupiedError.
    try:
        try:
            raise fake("UsernameNotOccupiedError")
        except Exception as cause:
            raise ValueError('No user has "x" as username') from cause
    except ValueError as error:
        assert type(telegram_client._classify(error)) is NotFound
    no_cause = ValueError('Cannot find any entity corresponding to "x"')
    assert type(telegram_client._classify(no_cause)) is NotFound
    assert type(telegram_client._classify(ValueError("other"))) is DataFetchError


def test_asyncpraw_request_exception_is_source_down():
    assert type(reddit_client._classify(fake("RequestException", "connect"))) is SourceDown


@pytest.mark.parametrize("status, expected", [(500, SourceDown), (503, SourceDown), (400, DataFetchError)])
def test_pytrends_response_error_by_status(status, expected):
    error = fake("ResponseError", "bad", response=SimpleNamespace(status_code=status))
    assert type(pytrends_client._classify(error)) is expected


@pytest.mark.parametrize(
    "message",
    ["ERROR: HTTP Error 503: Service Unavailable", "ERROR: Unable to download: The read operation timed out"],
)
def test_ytdlp_server_errors_and_timeouts_are_source_down(message):
    assert type(classify_ytdlp_error(Exception(message))) is SourceDown
