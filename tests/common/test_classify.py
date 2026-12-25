"""Classification of responses and exceptions into the source error vocabulary."""

import asyncio
from datetime import datetime, timezone

import httpx
import pytest

from connectors.common.classify import (
    error_for_exception,
    error_for_response,
    parse_retry_after,
)
from connectors.common.exceptions import (
    AuthFailed,
    BadData,
    Blocked,
    NotFound,
    RateLimited,
    SourceDown,
)


def _resp(status, *, headers=None, text="", ctype="application/json",
          url="https://api.x.io/p?apiKey=KEY123"):
    return httpx.Response(
        status,
        headers={"content-type": ctype, **(headers or {})},
        text=text,
        request=httpx.Request("GET", url),
    )


@pytest.mark.parametrize("status,cls", [
    (401, AuthFailed), (403, Blocked), (418, Blocked), (451, Blocked), (404, NotFound),
    (410, NotFound), (408, SourceDown), (429, RateLimited), (500, SourceDown),
    (503, SourceDown), (530, SourceDown), (400, BadData), (422, BadData), (302, Blocked),
])
def test_status_classes(status, cls):
    assert isinstance(error_for_response(_resp(status), source="x"), cls)


def test_530_is_source_down():
    e = error_for_response(_resp(530), source="arctic_shift")
    assert isinstance(e, SourceDown) and e.status == 530


def test_status_map_overrides():
    e = error_for_response(_resp(422), source="a", status_map={422: RateLimited})
    assert isinstance(e, RateLimited)


def test_error_carries_source_status_and_retry_after():
    e = error_for_response(_resp(429, headers={"Retry-After": "7"}), source="x")
    assert (e.source, e.status, e.retry_after) == ("x", 429, 7.0)
    assert str(e) == "x: HTTP 429 from api.x.io/p"


def test_retry_after_epoch_uses_the_current_time_by_default(monkeypatch):
    monkeypatch.setattr("time.time", lambda: 1766577600.0)
    r = _resp(429, headers={"x-ratelimit-reset": "1766577630"})
    assert error_for_response(r, source="x").retry_after == 30.0


def test_challenge_page_200_is_blocked():
    r = _resp(200, text="<html><title>Just a moment...</title>", ctype="text/html")
    assert isinstance(error_for_response(r, source="x"), Blocked)


def test_challenge_marker_outside_html_is_ignored():
    r = _resp(200, text='{"q": "_cf_chl_opt"}')
    assert error_for_response(r, source="x") is None


@pytest.mark.parametrize("path", ["scripts/jsd/main.js", "h/b/scripts/jsd/abc/main.js"])
def test_cloudflare_js_detection_script_is_not_a_challenge(path):
    page = f'<html><script src="/cdn-cgi/challenge-platform/{path}"></script>ok</html>'
    assert error_for_response(_resp(200, text=page, ctype="text/html"), source="x") is None


def test_challenge_options_script_is_blocked():
    page = "<script>window._cf_chl_opt={cvId: '3'};</script>"
    r = _resp(200, text=page, ctype="text/html")
    assert isinstance(error_for_response(r, source="x"), Blocked)


def test_html_when_json_expected_is_bad_data():
    r = _resp(200, text="<html>hi</html>", ctype="text/html")
    assert isinstance(error_for_response(r, source="x", expect_json=True), BadData)


def test_json_when_json_expected_is_none():
    assert error_for_response(_resp(200, text="[1]"), source="x", expect_json=True) is None


def test_ok_and_304_are_none():
    assert error_for_response(_resp(200, text="{}"), source="x") is None
    assert error_for_response(_resp(304), source="x") is None
    assert error_for_response(_resp(304), source="x", expect_json=True) is None


def test_message_has_no_secret():
    assert "KEY123" not in str(error_for_response(_resp(500), source="x", secrets=["KEY123"]))


def test_secret_in_path_is_masked():
    r = _resp(500, url="https://api.x.io/v6/KEY123/latest")
    e = error_for_response(r, source="x", secrets=["KEY123"])
    assert str(e) == "x: HTTP 500 from api.x.io/v6/<redacted>/latest"


def test_parse_retry_after_seconds_and_reset_headers():
    assert parse_retry_after(httpx.Headers({"Retry-After": "7"}), now_epoch=0) == 7.0
    assert parse_retry_after(httpx.Headers({"x-ratelimit-reset": "5"}), now_epoch=0) == 5.0
    assert parse_retry_after(
        httpx.Headers({"x-rate-limit-reset": "1766577630"}), now_epoch=1766577600
    ) == 30.0
    assert parse_retry_after(httpx.Headers({"ratelimit-reset": "9"}), now_epoch=0) == 9.0
    assert parse_retry_after(httpx.Headers({}), now_epoch=0) is None


def test_parse_retry_after_http_date():
    h = httpx.Headers({"Retry-After": "Wed, 24 Dec 2026 13:00:00 GMT"})
    now = datetime(2026, 12, 24, 12, tzinfo=timezone.utc).timestamp()
    assert parse_retry_after(h, now_epoch=now) == 3600.0


def test_parse_retry_after_date_without_zone_is_utc():
    h = httpx.Headers({"Retry-After": "Wed, 24 Dec 2026 13:00:00 -0000"})
    now = datetime(2026, 12, 24, 12, tzinfo=timezone.utc).timestamp()
    assert parse_retry_after(h, now_epoch=now) == 3600.0


@pytest.mark.parametrize("value,expected", [
    ("-5", 0.0), ("Wed, 24 Dec 2026 13:00:00 GMT", 0.0),
    ("soon", None), ("", None), ("nan", None), ("inf", None),
])
def test_parse_retry_after_clamps_and_rejects(value, expected):
    h = httpx.Headers({"Retry-After": value})
    assert parse_retry_after(h, now_epoch=2e9) == expected


def test_exceptions_mapped():
    req = httpx.Request("GET", "https://h/x")
    assert isinstance(
        error_for_exception(httpx.TooManyRedirects("loop", request=req), source="x"), Blocked
    )
    assert isinstance(
        error_for_exception(httpx.ReadTimeout("t", request=req), source="x"), SourceDown
    )
    assert isinstance(
        error_for_exception(httpx.ConnectError("c", request=req), source="x"), SourceDown
    )
    assert error_for_exception(ValueError("bug"), source="x") is None


@pytest.mark.parametrize("exc", [asyncio.TimeoutError(), ConnectionError(), OSError()])
def test_builtin_network_errors_are_source_down(exc):
    e = error_for_exception(exc, source="x")
    assert isinstance(e, SourceDown) and e.source == "x" and str(e)


def test_exception_message_is_redacted():
    exc = httpx.ConnectError("failed for https://h/KEY123/x?apiKey=OTHER")
    e = error_for_exception(exc, source="x", secrets=["KEY123"])
    assert "KEY123" not in str(e) and "OTHER" not in str(e)


def test_corrupt_body_is_bad_data():
    exc = httpx.DecodingError("bad gzip from https://h/x?apiKey=KEY123")
    e = error_for_exception(exc, source="x")
    assert isinstance(e, BadData) and e.source == "x" and "KEY123" not in str(e)


def test_source_error_is_returned_unchanged():
    original = Blocked("no", source="y")
    assert error_for_exception(original, source="x") is original


@pytest.mark.parametrize("status", [500, 502, 503])
def test_reset_headers_are_ignored_for_server_errors(status):
    # Reddit and Twitter send their window reset on every response.
    r = _resp(status, headers={"x-ratelimit-reset": "400", "x-rate-limit-reset": "400"})
    assert error_for_response(r, source="x", now_epoch=0).retry_after is None


def test_retry_after_is_kept_for_server_errors():
    r = _resp(503, headers={"Retry-After": "7", "x-ratelimit-reset": "400"})
    assert error_for_response(r, source="x", now_epoch=0).retry_after == 7.0


def test_reset_headers_are_read_for_rate_limited_statuses():
    r = _resp(429, headers={"x-ratelimit-reset": "5"})
    assert error_for_response(r, source="x", now_epoch=0).retry_after == 5.0
    mapped = _resp(503, headers={"ratelimit-reset": "9"})
    e = error_for_response(mapped, source="x", status_map={503: RateLimited}, now_epoch=0)
    assert isinstance(e, RateLimited) and e.retry_after == 9.0


def test_parse_retry_after_without_reset_headers():
    headers = httpx.Headers({"x-ratelimit-reset": "5"})
    assert parse_retry_after(headers, now_epoch=0, reset_headers=False) is None
