"""Map HTTP responses and transport exceptions onto the source error vocabulary."""

import asyncio
import math
import time
from collections.abc import Mapping, Sequence
from datetime import timezone
from email.utils import parsedate_to_datetime

import httpx

from .exceptions import (
    AuthFailed,
    BadData,
    Blocked,
    NotFound,
    RateLimited,
    SourceDown,
    SourceError,
)
from .redact import redact

# Bot walls that answer with a success status. Lower case.
CHALLENGE_MARKERS: tuple[str, ...] = (
    "cf-chl-",
    # No "challenge-platform" path: Cloudflare injects scripts from it into normal pages.
    "_cf_chl_opt",
    "<title>just a moment...</title>",
    "attention required! | cloudflare",
    "errors.edgesuite.net",
    "<title>access denied</title>",
)

_STATUS_ERRORS: dict[int, type[SourceError]] = {
    401: AuthFailed,
    403: Blocked,
    404: NotFound,
    408: SourceDown,
    410: NotFound,
    418: Blocked,
    429: RateLimited,
    451: Blocked,
}
_RESET_HEADERS = ("x-ratelimit-reset", "x-rate-limit-reset", "ratelimit-reset")
# A reset value above this is a Unix timestamp, not a number of seconds.
_EPOCH_THRESHOLD = 1e9


def _number(value: str) -> float | None:
    try:
        number = float(value)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _seconds_until_date(value: str, now_epoch: float) -> float | None:
    try:
        when = parsedate_to_datetime(value)
    except (ValueError, OverflowError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.timestamp() - now_epoch


def parse_retry_after(
    headers: httpx.Headers, *, now_epoch: float, reset_headers: bool = True
) -> float | None:
    """Seconds the source asked us to wait, or None if it did not say.

    `Retry-After` is always read. The rate-limit window resets
    (`x-ratelimit-reset` and kin) are read only if `reset_headers`: some
    sources send them on every response, so they mean a wait only on a
    rate-limit answer.
    """
    seconds = None
    retry_after = headers.get("retry-after")
    if retry_after is not None:
        seconds = _number(retry_after)
        if seconds is None:
            seconds = _seconds_until_date(retry_after, now_epoch)
    if seconds is None and reset_headers:
        reset = next((headers[name] for name in _RESET_HEADERS if name in headers), None)
        if reset is not None:
            seconds = _number(reset)
            if seconds is not None and seconds > _EPOCH_THRESHOLD:
                seconds -= now_epoch
    return None if seconds is None else max(seconds, 0.0)


def _is_json(response: httpx.Response) -> bool:
    try:
        response.json()
    except ValueError:
        return False
    return True


def _is_challenge(response: httpx.Response) -> bool:
    if "text/html" not in response.headers.get("content-type", "").lower():
        return False
    body = response.text.lower()
    return any(marker in body for marker in CHALLENGE_MARKERS)


def _error_class(response: httpx.Response, expect_json: bool) -> type[SourceError] | None:
    status = response.status_code
    if response.is_success or status == 304:
        if _is_challenge(response):
            return Blocked
        # A 304 has no body to decode.
        if expect_json and status != 304 and not _is_json(response):
            return BadData
        return None
    if status in _STATUS_ERRORS:
        return _STATUS_ERRORS[status]
    if 500 <= status < 600:
        return SourceDown
    if 300 <= status < 400:
        return Blocked
    return BadData


def error_for_response(
    response: httpx.Response,
    *,
    source: str,
    status_map: Mapping[int, type[SourceError]] | None = None,
    expect_json: bool = False,
    secrets: Sequence[str] = (),
    now_epoch: float | None = None,
) -> SourceError | None:
    """The error this response stands for, or None if it is usable.

    `status_map` overrides the default class for a status. Only a
    `RateLimited` takes its wait from the rate-limit reset headers.
    """
    status = response.status_code
    error_class = (status_map or {}).get(status) or _error_class(response, expect_json)
    if error_class is None:
        return None
    url = response.request.url
    message = redact(f"{source}: HTTP {status} from {url.host}{url.path}", secrets)
    return error_class(
        message,
        source=source,
        status=status,
        retry_after=parse_retry_after(
            response.headers,
            now_epoch=time.time() if now_epoch is None else now_epoch,
            reset_headers=issubclass(error_class, RateLimited),
        ),
    )


def error_for_exception(
    exc: BaseException, *, source: str, secrets: Sequence[str] = ()
) -> SourceError | None:
    """The error this exception stands for, or None if it is not the source's fault."""
    if isinstance(exc, SourceError):
        return exc
    if isinstance(exc, httpx.TooManyRedirects):
        return Blocked("redirect loop", source=source)
    # A corrupt body; httpx does not count this as a transport error.
    if isinstance(exc, httpx.DecodingError):
        return BadData(redact(exc, secrets) or type(exc).__name__, source=source)
    # asyncio.TimeoutError is not an OSError before Python 3.11.
    if isinstance(exc, (httpx.TimeoutException, asyncio.TimeoutError)):
        return SourceDown("timeout", source=source)
    if isinstance(exc, (httpx.TransportError, ConnectionError, OSError)):
        return SourceDown(redact(exc, secrets) or type(exc).__name__, source=source)
    return None
