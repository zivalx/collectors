"""Reddit OAuth listing client over MockTransport: token flow, parsing, limits, secrets."""

import base64
import logging
import subprocess
import sys
from datetime import datetime, timezone

import httpx
import pytest

from connectors.common.breaker import CircuitBreaker
from connectors.common.exceptions import (
    AuthFailed,
    BadData,
    NotFound,
    RateLimited,
    SourceDown,
)
from connectors.common.pacing import HostPacer
from connectors.common.status import InMemoryStatusStore
from connectors.reddit import RedditListingPage, RedditListingPost, RedditOAuthClient
from connectors.reddit.oauth import _build_http
from tests.support import FakeClock, RecordingSleep, fixture_json, mock_transport

UA = "connectors-test/1.0 (by u/test_owner)"
BASIC = base64.b64encode(b"CLIENT_ID:SECRET123").decode()
TOKEN = fixture_json("reddit_oauth/reddit_token.json")
NOW = 1_796_000_000


def recorded_listing():
    """The recorded listing, with each child's `_age_minutes` made a `created_utc`."""
    data = fixture_json("reddit_oauth/reddit_wsb_new.json")
    for child in data["data"]["children"]:
        post = child["data"]
        post["created_utc"] = NOW - post.pop("_age_minutes") * 60
    return data


LISTING = recorded_listing()


class Reddit:
    """Answers token requests with numbered tokens and listings from a queue."""

    def __init__(self, *listings, token=None):
        self.listings = list(listings)
        self.token = token
        self.requests = []
        self.token_requests = 0

    def __call__(self, request):
        self.requests.append(request)
        if request.url.host == "www.reddit.com":
            self.token_requests += 1
            if self.token is not None:
                return self.token
            body = {**TOKEN, "access_token": f"tok-{self.token_requests}"}
            return httpx.Response(200, json=body)
        answer = self.listings.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        if isinstance(answer, httpx.Response):
            return answer
        return httpx.Response(200, json=answer)

    @property
    def api_requests(self):
        return [r for r in self.requests if r.url.host == "oauth.reddit.com"]


def make(handler):
    """A client on a fake clock and transport."""
    clock = FakeClock()
    sleep = RecordingSleep(clock)
    breaker = CircuitBreaker("reddit", store=InMemoryStatusStore(), now=clock.now)
    # Only the test doubles: headers, rate and retries are the connector's own.
    http = _build_http(
        UA,
        1.0,
        transport=mock_transport(handler),
        sleep=sleep,
        rng=lambda: 0.0,
        clock_epoch=clock.epoch,
        pacer=HostPacer(clock=clock.monotonic),
        breaker=breaker,
    )
    client = RedditOAuthClient("CLIENT_ID", "SECRET123", UA, http=http)
    client._clock = clock.monotonic
    return client, clock, sleep, breaker


async def test_reddit_oauth_fetch_new_parses_listing():
    reddit = Reddit(LISTING)
    reddit.token = httpx.Response(200, json=TOKEN)
    client, _, sleep, _ = make(reddit)
    page = await client.fetch_new("wallstreetbets")

    assert isinstance(page, RedditListingPage) and page.after == "t3_page2"
    assert len(page.posts) == 7
    first = page.posts[0]
    assert isinstance(first, RedditListingPost)
    assert first.id == "1p01aaa" and first.fullname == "t3_1p01aaa"
    assert first.subreddit == "wallstreetbets"
    assert first.title.startswith("$NVDA") and first.text.startswith("DD:")
    assert first.score == 412 and first.num_comments == 93 and not first.stickied
    assert first.url == (
        "https://www.reddit.com/r/wallstreetbets/comments/1p01aaa/nvda_earnings_play_1220c_yolo/"
    )
    assert first.created == datetime.fromtimestamp(NOW - 300, timezone.utc)
    assert first.raw == LISTING["data"]["children"][0]["data"]
    hash(first)

    token_request, listing_request = reddit.requests
    assert token_request.method == "POST"
    assert str(token_request.url) == "https://www.reddit.com/api/v1/access_token"
    assert token_request.headers["authorization"] == f"Basic {BASIC}"
    assert token_request.content == b"grant_type=client_credentials"
    assert listing_request.url.path == "/r/wallstreetbets/new"
    assert dict(listing_request.url.params) == {"limit": "100", "raw_json": "1"}
    assert listing_request.headers["authorization"] == "bearer test-token-abc"
    assert {r.headers["user-agent"] for r in reddit.requests} == {UA}
    assert sleep.calls == [1.0]  # both hosts share one request per second


async def test_reddit_oauth_forwards_cursor_and_parses_empty_listing():
    reddit = Reddit(fixture_json("reddit_oauth/reddit_empty.json"))
    client, _, _, _ = make(reddit)
    page = await client.fetch_new("stocks", after="t3_page2", limit=25)
    assert page == RedditListingPage(posts=[], after=None)
    assert dict(reddit.api_requests[0].url.params) == {
        "limit": "25",
        "raw_json": "1",
        "after": "t3_page2",
    }


async def test_reddit_oauth_skips_malformed_children(caplog):
    good = {"id": "a", "permalink": "/r/x/comments/a/t/", "created_utc": 1_700_000_000}
    children = [
        {"kind": "t3", "data": good},
        {"kind": "t3"},
        "junk",
        {"data": {**good, "created_utc": "soon"}},
        {"data": {**good, "created_utc": 1e20}},
        {"data": {"id": "b", "created_utc": 1}},
    ]
    client, _, _, _ = make(Reddit({"data": {"children": children}}))
    with caplog.at_level(logging.WARNING):
        page = await client.fetch_new("x")
    [only] = page.posts
    assert only.fullname == "t3_a" and only.text == "" and only.score == 0
    assert only.created == datetime.fromtimestamp(1_700_000_000, timezone.utc)
    assert caplog.text.count("skipped a malformed post") == 5


@pytest.mark.parametrize(
    "body",
    [{"unexpected": True}, {"data": {}}, {"data": {"children": {}}}, {"data": []}, []],
)
async def test_reddit_oauth_bad_listing_is_bad_data(body):
    client, _, _, breaker = make(Reddit(body))
    with pytest.raises(BadData):
        await client.fetch_new("x")
    assert (await breaker.status()).consecutive_failures == 1


async def test_reddit_oauth_token_is_cached_until_it_expires():
    reddit = Reddit(LISTING, LISTING, LISTING)
    client, clock, _, _ = make(reddit)
    await client.fetch_new("a")
    await client.fetch_new("b")
    assert reddit.token_requests == 1
    clock.advance(86400 - 60)  # expiry, less the safety margin
    await client.fetch_new("c")
    assert reddit.token_requests == 2
    assert reddit.api_requests[-1].headers["authorization"] == "bearer tok-2"


@pytest.mark.parametrize("status", [400, 401, 403])
async def test_reddit_oauth_token_rejected_is_auth_failed(status):
    reddit = Reddit(token=httpx.Response(status, json={"error": status}))
    client, _, _, breaker = make(reddit)
    with pytest.raises(AuthFailed) as caught:
        await client.fetch_new("x")
    assert caught.value.status == status
    assert reddit.token_requests == 1 and reddit.api_requests == []
    assert (await breaker.status()).consecutive_failures == 1


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="<html>"),
        httpx.Response(200, json={"error": "nope"}),
        httpx.Response(200, json=[]),
        httpx.Response(200, json={"access_token": None}),
        httpx.Response(200, json={"access_token": "t", "expires_in": "soon"}),
    ],
)
async def test_reddit_oauth_bad_token_body_is_bad_data(response):
    client, _, _, _ = make(Reddit(token=response))
    with pytest.raises(BadData):
        await client.fetch_new("x")


async def test_reddit_oauth_401_refreshes_token_once():
    reddit = Reddit(httpx.Response(401), LISTING)
    client, _, _, breaker = make(reddit)
    page = await client.fetch_new("wallstreetbets")
    assert len(page.posts) == 7
    assert reddit.token_requests == 2
    assert reddit.api_requests[-1].headers["authorization"] == "bearer tok-2"
    assert (await breaker.status()).consecutive_failures == 0


async def test_reddit_oauth_second_401_is_auth_failed():
    reddit = Reddit(httpx.Response(401), httpx.Response(401))
    client, _, _, breaker = make(reddit)
    with pytest.raises(AuthFailed):
        await client.fetch_new("x")
    assert reddit.token_requests == 2 and len(reddit.api_requests) == 2
    assert (await breaker.status()).consecutive_failures == 1


async def test_reddit_oauth_low_remaining_pauses_until_reset():
    low = httpx.Response(
        200,
        json=LISTING,
        headers={"X-Ratelimit-Remaining": "1.0", "X-Ratelimit-Reset": "42"},
    )
    client, _, sleep, _ = make(Reddit(low, LISTING))
    await client.fetch_new("a")
    before = len(sleep.calls)
    await client.fetch_new("b")
    assert sleep.calls[before:] == [42.0]


@pytest.mark.parametrize(
    "headers",
    [
        {"X-Ratelimit-Remaining": "2", "X-Ratelimit-Reset": "42"},
        {"X-Ratelimit-Remaining": "0"},
        {"X-Ratelimit-Remaining": "x", "X-Ratelimit-Reset": "42"},
    ],
)
async def test_reddit_oauth_no_pause_when_not_needed(headers):
    client, _, sleep, _ = make(
        Reddit(httpx.Response(200, json=LISTING, headers=headers), LISTING)
    )
    await client.fetch_new("a")
    await client.fetch_new("b")
    assert max(sleep.calls) == 1.0


async def test_reddit_oauth_long_reset_is_not_waited_out():
    low = httpx.Response(
        200,
        json=LISTING,
        headers={"X-Ratelimit-Remaining": "0", "X-Ratelimit-Reset": "250"},
    )
    reddit = Reddit(low)
    client, _, _, _ = make(reddit)
    await client.fetch_new("a")
    with pytest.raises(RateLimited) as caught:
        await client.fetch_new("b")
    assert caught.value.retry_after == 250 and len(reddit.api_requests) == 1


async def test_reddit_oauth_429_waits_retry_after():
    reddit = Reddit(httpx.Response(429, headers={"Retry-After": "7"}), LISTING)
    client, _, sleep, _ = make(reddit)
    assert len((await client.fetch_new("a")).posts) == 7
    assert 7.0 in sleep.calls and len(reddit.api_requests) == 2


async def test_reddit_oauth_5xx_is_retried_then_source_down():
    reddit = Reddit(*[httpx.Response(503)] * 4)
    client, _, _, _ = make(reddit)
    with pytest.raises(SourceDown):
        await client.fetch_new("a")
    assert len(reddit.api_requests) == 4


async def test_reddit_oauth_unknown_subreddit_redirect_is_not_found():
    redirect = httpx.Response(302, headers={"Location": "/subreddits/search?q=nope"})
    reddit = Reddit(redirect)
    client, _, _, breaker = make(reddit)
    with pytest.raises(NotFound):
        await client.fetch_new("nope")
    assert len(reddit.requests) == 2
    assert (await breaker.status()).consecutive_failures == 0


async def test_reddit_oauth_secret_never_in_errors(caplog):
    leak = f"failed with SECRET123 {BASIC} tok-1"
    reddit = Reddit(*[httpx.ConnectError(leak)] * 4)
    client, _, _, breaker = make(reddit)
    with caplog.at_level(logging.DEBUG), pytest.raises(SourceDown) as caught:
        await client.fetch_new("x")
    status = await breaker.status()
    for text in (str(caught.value), status.last_error, caplog.text):
        for secret in ("SECRET123", BASIC, "tok-1"):
            assert secret not in text
    assert "<redacted>" in str(caught.value)
    assert caught.value.__cause__ is None and caught.value.__suppress_context__


async def test_reddit_oauth_closes_only_what_it_built():
    async with RedditOAuthClient("CLIENT_ID", "SECRET123", UA) as own:
        pass
    assert own._http._client.is_closed

    client, _, _, _ = make(Reddit())
    await client.aclose()
    assert not client._http._client.is_closed


def test_reddit_package_imports_without_asyncpraw():
    code = (
        "import sys; sys.modules['asyncpraw'] = None\n"
        "from connectors.reddit import RedditOAuthClient, RedditClientConfig\n"
        "try:\n"
        "    from connectors.reddit import RedditCollector\n"
        "except ImportError:\n"
        "    print('lazy')\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "lazy"
