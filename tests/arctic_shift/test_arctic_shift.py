"""Arctic Shift connector: post windows and comment trees over MockTransport."""

from datetime import date, datetime, timezone

import httpx
import pytest

from connectors.arctic_shift import (
    API_ROOT,
    ArchivePost,
    ArcticShiftClient,
    ArcticShiftConfig,
    count_comments,
    is_removed,
)
from connectors.arctic_shift.client import _build_http
from connectors.common.breaker import CircuitBreaker
from connectors.common.exceptions import BadData, RateLimited, SourceDown
from connectors.common.pacing import HostPacer
from connectors.common.status import InMemoryStatusStore
from tests.support import FakeClock, RecordingSleep, fixture_json, mock_transport


def make(handler):
    """A client on a fake clock and transport, with what it sent and waited."""
    clock = FakeClock()
    sleep = RecordingSleep(clock)
    seen = []

    def recording(request):
        seen.append(request)
        return handler(request)

    breaker = CircuitBreaker("arctic_shift", store=InMemoryStatusStore(), now=clock.now)
    # Only the test doubles: retries, pacing rate and status map are the connector's own.
    http = _build_http(
        ArcticShiftConfig(),
        transport=mock_transport(recording),
        sleep=sleep,
        rng=lambda: 0.0,
        clock_epoch=clock.epoch,
        pacer=HostPacer(clock=clock.monotonic),
        breaker=breaker,
    )
    return ArcticShiftClient(http=http), seen, sleep, breaker


def epoch(*ymd):
    return int(datetime(*ymd, tzinfo=timezone.utc).timestamp())


def post(i, created):
    return {"id": f"p{i}", "created_utc": created, "title": f"post {i}"}


def pages(*bodies):
    queue = list(bodies)
    return lambda request: httpx.Response(200, json={"data": queue.pop(0)})


async def test_search_posts_sends_window_and_keeps_raw():
    body = fixture_json("arctic_shift/posts_page.json")
    a, seen, _, _ = make(lambda request: httpx.Response(200, json=body))
    posts = await a.search_posts("stocks", after=10, before=20)
    assert str(seen[0].url).startswith(f"{API_ROOT}/posts/search?")
    assert dict(seen[0].url.params) == {
        "subreddit": "stocks",
        "after": "10",
        "before": "20",
        "sort": "asc",
        "limit": "100",
    }
    assert seen[0].headers["user-agent"] == "connectors/0.2 (arctic-shift reader)"
    assert seen[0].extensions["timeout"]["read"] == 120
    assert [p.id for p in posts] == ["1aaaaa", "1bbbbb", "1ccccc"]
    assert posts[2].created_utc == 1793491500.0
    assert [p.raw for p in posts] == body["data"]
    assert isinstance(posts[0], ArchivePost)


@pytest.mark.parametrize(
    "body",
    [{}, {"data": None}, {"data": {}}, [], {"data": ["x"]}, {"data": [{"id": "a"}]}],
)
async def test_search_posts_bad_shape(body):
    a, seen, _, breaker = make(lambda request: httpx.Response(200, json=body))
    with pytest.raises(BadData):
        await a.search_posts("stocks", after=1, before=2)
    assert len(seen) == 1
    assert (await breaker.status()).consecutive_failures == 1


async def test_post_missing_id_or_date_is_skipped_with_a_warning(caplog):
    body = {"data": [post(1, 10), {"id": "p2"}, {"created_utc": 12}, "x", post(4, 13)]}
    a, _, _, breaker = make(lambda request: httpx.Response(200, json=body))
    posts = await a.search_posts("stocks", after=1, before=20)
    assert [p.id for p in posts] == ["p1", "p4"]
    assert "skipped 3 malformed posts" in caplog.text
    assert (await breaker.status()).consecutive_failures == 0


async def test_iter_posts_pages_within_window():
    base = epoch(2026, 11, 1)
    page1 = [post(i, base + i) for i in range(100)]
    max_created_page1 = base + 99
    # The next page starts one second early, so it repeats the last post.
    page2 = [post(i, base + i) for i in range(99, 103)]
    a, seen, _, _ = make(pages(page1, page2))
    posts = [p async for p in a.iter_posts("stocks", date(2026, 11, 1), date(2026, 11, 8))]
    assert len(posts) == 103 and int(seen[1].url.params["after"]) == max_created_page1 - 1
    assert len({p.id for p in posts}) == 103
    assert len(seen) == 2
    assert int(seen[0].url.params["after"]) == base
    assert {int(r.url.params["before"]) for r in seen} == {epoch(2026, 11, 8)}


async def test_iter_posts_stops_when_a_full_page_brings_nothing_new():
    base = epoch(2026, 11, 1)
    full = [post(i, base) for i in range(100)]
    a, seen, _, _ = make(pages(full, full))
    posts = [p async for p in a.iter_posts("stocks", date(2026, 11, 1), date(2026, 11, 8))]
    assert len(posts) == 100 and len(seen) == 2


async def test_iter_posts_follows_a_full_page_with_a_skipped_post():
    base = epoch(2026, 11, 1)
    full = [post(i, base + i) for i in range(99)] + [{"id": "broken"}]
    a, seen, _, _ = make(pages(full, [post(200, base + 200)]))
    posts = [p async for p in a.iter_posts("stocks", date(2026, 11, 1), date(2026, 11, 2))]
    assert len(posts) == 100 and len(seen) == 2


async def test_iter_posts_walks_windows_and_dedupes_across_them():
    a, seen, sleep, _ = make(pages([post(1, 5)], [post(1, 5), post(2, 6), post(2, 6)], []))
    posts = [p async for p in a.iter_posts("stocks", date(2026, 11, 1), date(2026, 11, 18))]
    assert [p.id for p in posts] == ["p1", "p2"]
    windows = [(int(r.url.params["after"]), int(r.url.params["before"])) for r in seen]
    assert windows == [
        (epoch(2026, 11, 1), epoch(2026, 11, 8)),
        (epoch(2026, 11, 8), epoch(2026, 11, 15)),
        (epoch(2026, 11, 15), epoch(2026, 11, 18)),
    ]
    assert sleep.calls == [8.0, 8.0]  # one request per 8 seconds


async def test_iter_posts_rejects_an_empty_window():
    a, seen, _, _ = make(pages([]))
    with pytest.raises(ValueError):
        [p async for p in a.iter_posts("s", date(2026, 11, 1), date(2026, 11, 8), window_days=0)]
    assert seen == []


async def test_422_is_rate_limited_and_retried_with_reset():
    responses = [
        httpx.Response(
            422,
            json={"error": "Timeout. Maybe slow down a bit"},
            headers={"x-ratelimit-reset": "5"},
        ),
        httpx.Response(200, json={"data": []}),
    ]
    a, seen, sleep, _ = make(lambda request: responses.pop(0))
    assert await a.search_posts("stocks", after=1, before=2) == []
    assert sleep.calls[0] == 5.0 and len(seen) == 2


async def test_rate_limit_waits_up_to_five_minutes():
    responses = [
        httpx.Response(422, headers={"Retry-After": "290"}),
        httpx.Response(200, json={"data": []}),
    ]
    a, seen, sleep, _ = make(lambda request: responses.pop(0))
    assert await a.search_posts("stocks", after=1, before=2) == []
    assert sleep.calls[0] == pytest.approx(290.0) and len(seen) == 2


async def test_422_every_time_ends_as_rate_limited():
    a, seen, _, _ = make(lambda request: httpx.Response(422))
    with pytest.raises(RateLimited):
        await a.search_posts("stocks", after=1, before=2)
    assert len(seen) == 6


async def test_530_retried_then_source_down():
    a, seen, sleep, _ = make(lambda request: httpx.Response(530))
    with pytest.raises(SourceDown):
        await a.search_posts("stocks", after=1, before=2)
    assert len(seen) == 6
    # base 15 s doubling to at most 300 s, less the 20% jitter at rng() == 0
    assert sleep.calls == pytest.approx([12.0, 24.0, 48.0, 96.0, 192.0])


async def test_comment_tree_returns_the_response():
    body = fixture_json("arctic_shift/comment_tree.json")
    a, seen, _, _ = make(lambda request: httpx.Response(200, json=body))
    assert await a.comment_tree("1aaaaa") == body
    assert seen[0].url.path == "/api/comments/tree"
    assert dict(seen[0].url.params) == {"link_id": "t3_1aaaaa", "limit": "9999"}
    assert seen[0].extensions["timeout"]["read"] == 300


async def test_comment_tree_bad_shape():
    a, _, _, breaker = make(lambda request: httpx.Response(200, json=[1, 2]))
    with pytest.raises(BadData):
        await a.comment_tree("1aaaaa")
    assert (await breaker.status()).consecutive_failures == 1


def test_count_and_removed():
    tree = fixture_json("arctic_shift/comment_tree.json")
    assert count_comments(tree["data"]) == (3, 3)
    assert count_comments(None) == (0, 0)

    assert not is_removed({"title": "t", "selftext": ""})
    assert is_removed({"removed_by_category": "moderator"})
    assert is_removed({"selftext": "[removed]"})
    assert is_removed({"selftext": "[deleted]"})
    assert is_removed({"title": "[deleted by user]"})
    assert is_removed({"title": "[removed]"})


async def test_client_closes_only_what_it_built():
    async with ArcticShiftClient() as own:
        pass
    assert own._http._client.is_closed

    a, _, _, _ = make(pages([]))
    await a.aclose()
    assert not a._http._client.is_closed
