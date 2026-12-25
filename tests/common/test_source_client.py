"""SourceClient: retries, pacing, the breaker, and secret-free errors and logs."""

import asyncio
import logging
import traceback
from datetime import timedelta
from email.utils import format_datetime

import httpx
import pytest

import connectors
import connectors.common
from connectors.common import guard
from connectors.common.breaker import BreakerPolicy, CircuitBreaker
from connectors.common.exceptions import (
    AuthFailed,
    BadData,
    Blocked,
    NotFound,
    RateLimited,
    SourceCoolingDown,
    SourceDown,
)
from connectors.common.pacing import MAX_PAUSE, HostPacer
from connectors.common.source_client import RetryPolicy, SourceClient
from connectors.common.status import InMemoryStatusStore
from tests.support import FakeClock, RecordingSleep, mock_transport


class RecordingPacer(HostPacer):
    """Remembers each pause as (host, seconds, clock time) and each rate set."""

    def __init__(self, clock):
        super().__init__(clock=clock)
        self.pauses = []
        self.rates = []
        self._now = clock

    def pause(self, host, seconds):
        self.pauses.append((host, seconds, self._now()))
        super().pause(host, seconds)

    def set_rate(self, host, per_second):
        self.rates.append((host, per_second))
        super().set_rate(host, per_second)


def make(handler, *, threshold=5, **kw):
    clock = FakeClock()
    sleep = RecordingSleep(clock)
    seen = []

    def recording(request):
        seen.append(request)
        return handler(request)

    kw.setdefault("rng", lambda: 0.0)
    client = SourceClient(
        "t",
        transport=mock_transport(recording),
        sleep=sleep,
        clock_epoch=clock.epoch,
        pacer=RecordingPacer(clock.monotonic),
        breaker=CircuitBreaker(
            "t",
            store=InMemoryStatusStore(),
            policy=BreakerPolicy(failure_threshold=threshold),
            now=clock.now,
        ),
        **kw,
    )
    return client, clock, sleep, seen


def replies(*responses):
    """A handler that gives each response in turn, then repeats the last."""
    queue = list(responses)

    def handler(request):
        status, kwargs = queue.pop(0) if len(queue) > 1 else queue[0]
        return httpx.Response(status, **kwargs)

    return handler


def reply(status, **kwargs):
    return status, kwargs


async def failures(client):
    return (await client._breaker.status()).consecutive_failures


async def test_retries_source_down_then_succeeds():
    c, _, sleep, seen = make(replies(reply(503), reply(503), reply(200)))
    r = await c.get("https://h/x")
    assert r.status_code == 200 and len(seen) == 3
    assert sleep.calls == [pytest.approx(0.8), pytest.approx(1.6)]
    assert await failures(c) == 0


@pytest.mark.parametrize(
    "status, error",
    [(403, Blocked), (401, AuthFailed), (404, NotFound), (400, BadData)],
)
async def test_no_retry_on_blocked_auth_notfound_baddata(status, error):
    c, _, sleep, seen = make(replies(reply(status)))
    with pytest.raises(error):
        await c.get("https://h/x")
    assert len(seen) == 1 and sleep.calls == []


async def test_retry_after_honoured():
    c, _, sleep, _ = make(
        replies(reply(429, headers={"Retry-After": "7"}), reply(200))
    )
    await c.get("https://h/x")
    assert sleep.calls[0] == 7.0


async def test_x_ratelimit_reset_honoured():
    c, _, sleep, _ = make(
        replies(reply(429, headers={"x-ratelimit-reset": "5"}), reply(200))
    )
    await c.get("https://h/x")
    assert sleep.calls[0] == 5.0


async def test_retry_after_jitter_only_lengthens():
    c, _, sleep, _ = make(
        replies(reply(429, headers={"Retry-After": "10"}), reply(200)),
        rng=lambda: 0.5,
    )
    await c.get("https://h/x")
    assert sleep.calls == [pytest.approx(11.0)]


async def test_jitter_never_sleeps_past_max_retry_after():
    c, _, sleep, _ = make(
        replies(reply(429, headers={"Retry-After": "110"}), reply(200)),
        rng=lambda: 1.0,
    )
    await c.get("https://h/x")
    assert sleep.calls == [120.0]


async def test_backoff_is_capped_at_max_delay():
    c, _, sleep, _ = make(
        replies(reply(503)),
        retry=RetryPolicy(max_attempts=4, base_delay=10.0, max_delay=15.0, jitter=0),
    )
    with pytest.raises(SourceDown):
        await c.get("https://h/x")
    assert sleep.calls == [10.0, 15.0, 15.0]


async def test_rate_limited_pauses_host_for_other_callers():
    c, clock, _, _ = make(
        replies(reply(429, headers={"Retry-After": "7"}), reply(200))
    )
    start = clock.monotonic()
    await c.get("https://h/x")
    assert c._pacer.pauses == [("h", 7.0, start)]


async def test_rate_limited_on_the_last_attempt_still_pauses_host():
    c, _, _, _ = make(
        replies(reply(429, headers={"Retry-After": "7"})),
        retry=RetryPolicy(max_attempts=1),
    )
    with pytest.raises(RateLimited):
        await c.get("https://h/x")
    assert [p[:2] for p in c._pacer.pauses] == [("h", 7.0)]


async def test_long_retry_after_raises_at_once_and_sets_cooldown():
    c, clock, sleep, seen = make(
        replies(reply(429, headers={"Retry-After": "3600"})), threshold=1
    )
    with pytest.raises(RateLimited) as ei:
        await c.get("https://h/x")
    assert ei.value.retry_after == 3600 and sleep.calls == [] and len(seen) == 1
    until = (await c._breaker.status()).cooldown_until
    assert until >= clock.now() + timedelta(seconds=3600)
    assert [p[:2] for p in c._pacer.pauses] == [("h", MAX_PAUSE)]


async def test_long_retry_after_on_503_raises_at_once():
    c, _, sleep, seen = make(replies(reply(503, headers={"Retry-After": "3600"})))
    with pytest.raises(SourceDown):
        await c.get("https://h/x")
    assert sleep.calls == [] and len(seen) == 1
    # A server error does not pause the host: the next call is sent.
    assert c._pacer.pauses == []
    with pytest.raises(SourceDown):
        await c.get("https://h/x")
    assert len(seen) == 2


async def test_short_retry_after_on_503_is_waited_and_retried_without_pause():
    c, _, sleep, seen = make(
        replies(reply(503, headers={"Retry-After": "7"}), reply(200))
    )
    assert (await c.get("https://h/x")).status_code == 200
    assert sleep.calls == [7.0] and len(seen) == 2 and c._pacer.pauses == []


async def test_503_with_reset_header_is_retried_normally():
    # Reddit sends X-Ratelimit-Reset (up to 600 s) on every response, 5xx included.
    c, _, sleep, seen = make(
        replies(reply(503, headers={"x-ratelimit-reset": "400"}), reply(200))
    )
    assert (await c.get("https://h/x")).status_code == 200
    assert sleep.calls == [pytest.approx(0.8)] and len(seen) == 2
    assert c._pacer.pauses == [] and await failures(c) == 0


async def test_429_with_long_reset_header_still_pauses_host():
    c, _, sleep, seen = make(replies(reply(429, headers={"x-ratelimit-reset": "400"})))
    with pytest.raises(RateLimited) as ei:
        await c.get("https://h/x")
    assert ei.value.retry_after == 400 and sleep.calls == [] and len(seen) == 1
    assert [p[:2] for p in c._pacer.pauses] == [("h", MAX_PAUSE)]


async def test_validator_rate_limited_takes_reset_header_when_it_gives_no_wait():
    def validate(response):
        if response.json()["limited"]:
            raise RateLimited("t: slow down", source="t")

    c, _, sleep, _ = make(
        replies(
            reply(200, json={"limited": True}, headers={"x-ratelimit-reset": "5"}),
            reply(200, json={"limited": False}),
        )
    )
    await c.get("https://h/x", validate=validate)
    assert sleep.calls == [5.0]


async def test_http_date_retry_after_raises_at_once_and_sets_cooldown():
    later = format_datetime(FakeClock().now() + timedelta(hours=1), usegmt=True)
    c, clock, sleep, seen = make(
        replies(reply(429, headers={"Retry-After": later})), threshold=1
    )
    with pytest.raises(RateLimited):
        await c.get("https://h/x")
    assert sleep.calls == [] and len(seen) == 1
    until = (await c._breaker.status()).cooldown_until
    assert until >= clock.now() + timedelta(seconds=3600)


async def test_next_call_to_a_long_paused_host_raises_at_once():
    c, clock, sleep, seen = make(
        replies(reply(429, headers={"Retry-After": "3600"}), reply(200))
    )
    with pytest.raises(RateLimited):
        await c.get("https://h/x")
    clock.advance(10)
    with pytest.raises(RateLimited, match="host paused") as ei:
        await c.get("https://h/x")
    assert ei.value.retry_after == pytest.approx(MAX_PAUSE - 10)
    assert sleep.calls == [] and len(seen) == 1
    assert await failures(c) == 2
    # Another host is not held, and this one is free once the pause ends.
    await c.get("https://other/x")
    clock.advance(MAX_PAUSE)
    await c.get("https://h/x")
    assert sleep.calls == [] and len(seen) == 3


async def test_short_pause_is_waited_out():
    c, _, sleep, seen = make(replies(reply(200)))
    c._pacer.pause("h", 7)
    await c.get("https://h/x")
    assert sleep.calls == [pytest.approx(7.0)] and len(seen) == 1


@pytest.mark.parametrize("retry_after", [10.0, 120.0, 3600.0])
def test_delay_is_never_shorter_than_retry_after(retry_after):
    policy = RetryPolicy()
    assert policy.delay(1, retry_after, 0.0) >= retry_after
    assert policy.delay(1, retry_after, 0.999) >= retry_after


async def test_530_is_source_down_and_retried_then_raises():
    c, _, _, seen = make(replies(reply(530)))
    with pytest.raises(SourceDown) as ei:
        await c.get("https://h/x")
    assert ei.value.status == 530 and len(seen) == 3
    assert await failures(c) == 1


async def test_redirect_loop_is_blocked():
    def handler(request):
        other = "/b" if request.url.path == "/a" else "/a"
        return httpx.Response(302, headers={"Location": other})

    c, _, sleep, seen = make(handler)
    with pytest.raises(Blocked, match="redirect loop"):
        await c.get("https://h/a")
    assert len(seen) <= 11 and sleep.calls == []


async def test_challenge_page_is_blocked_not_retried():
    page = "<html><title>Just a moment...</title></html>"
    c, _, sleep, seen = make(replies(reply(200, html=page)))
    with pytest.raises(Blocked):
        await c.get("https://h/x")
    assert len(seen) == 1 and sleep.calls == []


async def test_transport_error_retried():
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(200)

    c, _, sleep, seen = make(handler)
    assert (await c.get("https://h/x")).status_code == 200
    assert len(seen) == 2 and sleep.calls == [pytest.approx(0.8)]


async def test_other_exceptions_pass_unchanged():
    def handler(request):
        raise KeyError("bug")

    c, _, sleep, seen = make(handler)
    with pytest.raises(KeyError):
        await c.get("https://h/x")
    assert len(seen) == 1 and sleep.calls == []
    assert await failures(c) == 0


async def test_breaker_refuses_without_network_call():
    c, _, _, seen = make(replies(reply(500)), threshold=2)
    for _ in range(2):
        with pytest.raises(SourceDown):
            await c.get("https://h/x")
    with pytest.raises(SourceCoolingDown):
        await c.get("https://h/x")
    assert len(seen) == 2 * 3


async def test_pass_statuses_returned():
    c, _, _, _ = make(replies(reply(304)))
    assert (await c.get("https://h/x", pass_statuses={304})).status_code == 304


async def test_passed_error_status_counts_as_success():
    c, _, _, seen = make(replies(reply(404)))
    assert (await c.get("https://h/x", pass_statuses={404})).status_code == 404
    assert len(seen) == 1
    assert (await c._breaker.status()).last_success_at is not None


async def test_status_map_and_expect_json():
    c, _, _, _ = make(replies(reply(403)), status_map={403: AuthFailed})
    with pytest.raises(AuthFailed):
        await c.get("https://h/x")
    c, _, _, _ = make(replies(reply(200, text="nope")))
    with pytest.raises(BadData):
        await c.get("https://h/x", expect_json=True)


async def test_secret_not_in_error_message():
    c, _, _, _ = make(replies(reply(500)), secrets=["KEY123"])
    with pytest.raises(SourceDown) as ei:
        await c.get("https://h/x", params={"apiKey": "KEY123"})
    assert "KEY123" not in str(ei.value)
    assert "KEY123" not in (await c._breaker.status()).last_error


@pytest.mark.parametrize("secret", ["KEY123", "KE Y123"])
async def test_formatted_traceback_has_no_secret(secret):
    def handler(request):
        raise httpx.ConnectError(f"cannot reach {request.url}", request=request)

    c, _, _, _ = make(handler, secrets=[secret])
    with pytest.raises(SourceDown) as ei:
        await c.get(f"https://h/v6/{secret}/pair")
    text = "".join(traceback.format_exception(ei.type, ei.value, ei.tb))
    assert "Y123" not in str(ei.value)
    assert "ConnectError" not in text
    assert "Y123" not in "".join(traceback.format_exception(ei.value))
    assert "Y123" not in (await c._breaker.status()).last_error


async def test_logs_one_line_per_attempt_and_no_secret(caplog):
    caplog.set_level(logging.INFO)
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            raise httpx.ConnectError(str(request.url), request=request)
        return httpx.Response(200)

    c, _, _, _ = make(handler, secrets=["KEY123"])
    await c.get("https://h/v6/KEY123/pair", params={"apiKey": "OTHER9"})
    ours = [
        r.getMessage()
        for r in caplog.records
        if r.name == "connectors.common.source_client"
    ]
    assert ours == [
        "source_request source=t host=h status=SourceDown attempt=1",
        "source_request source=t host=h status=200 attempt=2",
    ]
    # httpx logs the full URL itself.
    assert any(r.name == "httpx" for r in caplog.records)
    assert "KEY123" not in caplog.text and "OTHER9" not in caplog.text


async def test_httpx_logs_outside_a_source_client_are_untouched(caplog):
    caplog.set_level(logging.INFO)
    transport = mock_transport(lambda request: httpx.Response(200))
    async with httpx.AsyncClient(transport=transport) as plain:
        await plain.get("https://h/x?a=1")
    assert "https://h/x?a=1" in caplog.text


async def test_get_json_returns_data():
    c, _, _, _ = make(replies(reply(200, json={"a": 1})))
    assert await c.get_json("https://h/x") == {"a": 1}


async def test_get_json_passed_status_is_none_and_not_decoded():
    checked = []
    c, _, _, _ = make(replies(reply(304)))
    data = await c.get_json(
        "https://h/x", pass_statuses={304}, validate_json=checked.append
    )
    assert data is None and checked == []
    assert await failures(c) == 0


async def test_get_json_bad_json_is_bad_data():
    c, _, sleep, seen = make(replies(reply(200, text="{not json")), threshold=1)
    with pytest.raises(BadData) as ei:
        await c.get_json("https://h/x")
    assert ei.value.status == 200
    assert len(seen) == 1 and sleep.calls == []
    assert await failures(c) == 1


async def test_validate_json_receives_decoded_data():
    received = []
    c, _, _, _ = make(replies(reply(200, json=[1, 2])))
    assert await c.get_json("https://h/x", validate_json=received.append) == [1, 2]
    assert received == [[1, 2]]


async def test_validate_rate_limited_is_retried_and_honours_retry_after():
    def validate_json(data):
        if "Note" in data:
            raise RateLimited("slow down", source="t", retry_after=9)

    c, _, sleep, seen = make(
        replies(reply(200, json={"Note": "x"}), reply(200, json={"ok": True}))
    )
    data = await c.get_json("https://h/x", validate_json=validate_json)
    assert data == {"ok": True} and len(seen) == 2 and sleep.calls == [9.0]
    assert [p[:2] for p in c._pacer.pauses] == [("h", 9.0)]


async def test_validate_bad_data_is_not_retried_and_counts():
    def validate(response):
        try:
            {}["KEY123"]
        except KeyError:
            raise BadData("no field for KEY123", source="t")

    c, _, sleep, seen = make(replies(reply(200)), secrets=["KEY123"], threshold=1)
    with pytest.raises(BadData) as ei:
        await c.post("https://h/x", validate=validate)
    assert len(seen) == 1 and sleep.calls == []
    assert await failures(c) == 1
    text = "".join(traceback.format_exception(ei.type, ei.value, ei.tb))
    assert "KEY123" not in str(ei.value) and "KeyError" not in text


async def test_validate_other_errors_pass_unchanged():
    def validate(response):
        raise OSError("disk")

    c, _, _, seen = make(replies(reply(200)))
    with pytest.raises(OSError, match="disk"):
        await c.get("https://h/x", validate=validate)
    assert len(seen) == 1


async def test_validate_not_called_for_error_responses():
    called = []
    c, _, _, _ = make(replies(reply(403)))
    with pytest.raises(Blocked):
        await c.get("https://h/x", validate=called.append)
    assert called == []


async def test_per_second_set_once_per_host():
    c, _, _, _ = make(replies(reply(200)), per_second=2)
    for url in ("https://h/x", "https://h/y", "https://other/z"):
        await c.get(url)
    assert c._pacer.rates == [("h", 2), ("other", 2)]


async def test_cookies_persist_and_context_manager_closes():
    c, _, _, seen = make(replies(reply(200, headers={"Set-Cookie": "s=1"})))
    async with c as client:
        await client.get("https://h/x")
        await client.get("https://h/x")
    assert client.cookies["s"] == "1" and seen[1].headers["cookie"] == "s=1"
    assert client._client.is_closed


async def test_defaults_come_from_guard():
    c = SourceClient("t", transport=mock_transport(lambda r: httpx.Response(200)))
    assert c._breaker is guard.breaker_for("t")
    assert c._pacer is guard.default_pacer()
    await c.aclose()


async def test_configure_after_construction_takes_effect():
    store = InMemoryStatusStore()
    c = SourceClient("t", transport=mock_transport(lambda r: httpx.Response(200)))
    guard.configure(store=store)
    await c.get("https://h/x")
    assert c._breaker is guard.breaker_for("t")
    assert [s.source for s in await store.load_all()] == ["t"]
    await c.aclose()


@pytest.mark.parametrize("package", [connectors, connectors.common])
def test_exports(package):
    names = (
        "SourceError RateLimited Blocked SourceDown NotFound AuthFailed BadData "
        "Incomplete SourceCoolingDown SourceClient RetryPolicy CircuitBreaker "
        "BreakerPolicy StatusStore InMemoryStatusStore JsonFileStatusStore "
        "SourceStatus SourceState expect guarded configure source_statuses"
    ).split()
    assert set(names) <= set(package.__all__)
    assert all(hasattr(package, name) for name in names)


def test_retry_policy_needs_an_attempt():
    with pytest.raises(ValueError):
        RetryPolicy(max_attempts=0)


async def test_get_parsed_returns_what_parse_makes():
    client, _, _, seen = make(replies(reply(200, json={"a": 2})))
    assert await client.get_parsed("https://h/x", lambda data: data["a"] * 2, params={"q": "x"}) == 4
    assert seen[0].url.params["q"] == "x"


@pytest.mark.parametrize(
    "error",
    [AttributeError, KeyError, IndexError, TypeError, ValueError, OverflowError, OSError],
)
async def test_get_parsed_shape_error_is_bad_data_and_counted(error):
    def parse(data):
        raise error("secret-in-shape-error")

    client, _, _, seen = make(replies(reply(200, json={})), threshold=1)
    with pytest.raises(BadData) as caught:
        await client.get_parsed("https://h/x", parse)
    assert str(caught.value) == "t: unexpected payload"
    assert caught.value.__cause__ is None and caught.value.__suppress_context__
    assert len(seen) == 1
    with pytest.raises(SourceCoolingDown):
        await client.get_parsed("https://h/x", parse)


async def test_get_parsed_retries_a_retryable_source_error():
    def parse(data):
        if data["limited"]:
            raise RateLimited("t: slow down", source="t", retry_after=5)
        return "ok"

    client, _, sleep, seen = make(
        replies(reply(200, json={"limited": True}), reply(200, json={"limited": False}))
    )
    assert await client.get_parsed("https://h/x", parse) == "ok"
    assert len(seen) == 2 and sleep.calls == [5]


async def test_get_parsed_passed_status_is_none_and_not_parsed():
    client, _, _, _ = make(replies(reply(403, text="no")))
    assert await client.get_parsed("https://h/x", lambda data: 1 / 0, pass_statuses={403}) is None


async def test_hosts_with_one_pace_key_share_the_rate():
    c, _, sleep, seen = make(replies(reply(200)), per_second=1, pace_key="x")
    await c.get("https://a.x/1")
    await c.get("https://b.x/2")
    await c.get("https://a.x/3")
    assert [r.url.host for r in seen] == ["a.x", "b.x", "a.x"]
    assert sleep.calls == [pytest.approx(1.0), pytest.approx(1.0)]
    assert c._pacer.rates == [("x", 1)]


async def test_a_429_on_one_host_holds_the_others_of_its_pace_key(caplog):
    handler = replies(reply(429, headers={"Retry-After": "600"}), reply(200))
    c, _, _, seen = make(handler, pace_key="x")
    with caplog.at_level(logging.INFO, logger="connectors"):
        with pytest.raises(RateLimited):
            await c.get("https://a.x/")
        with pytest.raises(RateLimited) as held:
            await c.get("https://b.x/")
    assert held.value.retry_after == pytest.approx(MAX_PAUSE)
    assert len(seen) == 1
    assert {p[0] for p in c._pacer.pauses} == {"x"}
    assert "host=b.x" in caplog.text and "host=x " not in caplog.text


async def test_a_short_pause_is_waited_out_by_the_other_host():
    c, _, sleep, _ = make(
        replies(reply(429, headers={"Retry-After": "9"}), reply(200)),
        pace_key="x",
        retry=RetryPolicy(max_attempts=1),
    )
    with pytest.raises(RateLimited):
        await c.get("https://a.x/")
    await c.get("https://b.x/")
    assert sleep.calls == [pytest.approx(9.0)]
