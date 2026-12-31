"""The one way a connector talks HTTP: paced, retried, guarded and secret-free."""

import asyncio
import copy
import logging
import random
import time
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, TypeVar
from urllib.parse import quote

import httpx

from . import guard
from .breaker import CircuitBreaker
from .classify import error_for_exception, error_for_response, parse_retry_after
from .exceptions import RETRYABLE, BadData, RateLimited, SourceError
from .pacing import MAX_PAUSE, HostPacer
from .redact import redact

logger = logging.getLogger(__name__)

T = TypeVar("T")

# What a parser raises on a payload of the wrong shape; pydantic errors are ValueErrors.
# OSError: `datetime.fromtimestamp` on an absurd timestamp (EOVERFLOW); parsers are pure.
_SHAPE_ERRORS = (
    AttributeError,
    KeyError,
    IndexError,
    TypeError,
    ValueError,
    OverflowError,
    OSError,
)

# The secrets of the request this task is sending; None outside a SourceClient.
_sending: ContextVar[tuple[str, ...] | None] = ContextVar("_sending", default=None)


class _RedactWhileSending(logging.Filter):
    """httpx logs every request's full URL; mask it for the requests we send."""

    def filter(self, record: logging.LogRecord) -> bool:
        secrets = _sending.get()
        if secrets is not None:
            record.msg, record.args = redact(record.getMessage(), secrets), ()
        return True


logging.getLogger("httpx").addFilter(_RedactWhileSending())


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 3
    base_delay: float = 1.0
    max_delay: float = 30.0
    jitter: float = 0.2
    max_retry_after: float = 120.0  # a longer Retry-After is not waited out

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError(f"max_attempts must be at least 1, got {self.max_attempts}")

    def delay(self, attempt: int, retry_after: float | None, roll: float) -> float:
        """Seconds to wait after failed attempt number `attempt`; `roll` is in [0, 1).

        Never less than `retry_after`. Jitter takes the wait no further than
        `max_retry_after`; a `retry_after` above that is returned as it is, and
        the caller gives up instead of waiting.
        """
        if retry_after is None:
            backoff = min(self.base_delay * 2 ** (attempt - 1), self.max_delay)
            return backoff * (1 + self.jitter * (2 * roll - 1))
        # Jitter only lengthens: the source asked for at least this long.
        jittered = retry_after * (1 + self.jitter * roll)
        return max(retry_after, min(jittered, self.max_retry_after))


class SourceClient:
    """An httpx client for one source.

    Each call is one outcome on the source's breaker, however many attempts it
    takes. Errors are `SourceError`s with secrets masked and nothing chained.
    Rates and pauses are per host, or shared by every host under `pace_key`.
    """

    def __init__(
        self,
        source: str,
        *,
        headers: Mapping[str, str] | None = None,
        timeout: float = 30.0,
        per_second: float | None = None,
        pace_key: str | None = None,
        retry: RetryPolicy = RetryPolicy(),
        status_map: Mapping[int, type[SourceError]] | None = None,
        secrets: Sequence[str] = (),
        follow_redirects: bool = True,
        max_redirects: int = 10,
        breaker: CircuitBreaker | None = None,
        pacer: HostPacer | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rng: Callable[[], float] = random.random,
        clock_epoch: Callable[[], float] = time.time,
    ) -> None:
        self.source = source
        secrets = (secrets,) if isinstance(secrets, str) else tuple(filter(None, secrets))
        self._secrets: tuple[str, ...] = ()
        for secret in secrets:
            self.add_secret(secret)
        self._per_second = per_second
        self._pace_key = pace_key
        self._retry = retry
        self._status_map = status_map
        self._own_breaker = breaker
        self._pacer = guard.default_pacer() if pacer is None else pacer
        self._sleep = sleep
        self._rng = rng
        self._clock_epoch = clock_epoch
        self._rated_keys: set[str] = set()
        self._client = httpx.AsyncClient(
            headers=headers,
            timeout=timeout,
            follow_redirects=follow_redirects,
            max_redirects=max_redirects,
            transport=transport,
        )

    @property
    def _breaker(self) -> CircuitBreaker:
        """The injected breaker, else the registry's, looked up on each call.

        A `guard.configure()` after this client was built then takes effect.
        """
        if self._own_breaker is not None:
            return self._own_breaker
        return guard.breaker_for(self.source)

    def with_source(self, source: str) -> "SourceClient":
        """This client under another source name, for endpoints that fail apart.

        The view has that source's breaker from the registry, never one injected
        here, and its errors carry the name. Connections, pacing, retries and
        the secrets known so far are shared: close only the original.
        """
        view = copy.copy(self)
        view.source = source
        view._own_breaker = None
        return view

    def add_secret(self, secret: str) -> None:
        """Also mask `secret`, such as a token learnt after construction."""
        if secret:
            # A URL in an exception message holds the percent-encoded form.
            self._secrets = tuple({*self._secrets, secret, quote(secret)})

    def pause(self, url: str, seconds: float) -> None:
        """Hold calls to `url`'s host, or the whole pace key, for `seconds`."""
        self._pacer.pause(self._pace_key or httpx.URL(url).host, seconds)

    @property
    def cookies(self) -> httpx.Cookies:
        return self._client.cookies

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> "SourceClient":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        data: Mapping[str, Any] | None = None,
        content: bytes | None = None,
        pass_statuses: Collection[int] = (),
        expect_json: bool = False,
        validate: Callable[[httpx.Response], None] | None = None,
    ) -> httpx.Response:
        """Send, retrying what a retry can fix, and return a usable response.

        A status in `pass_statuses` is returned unclassified. `validate` checks
        the body of each usable response; a `SourceError` it raises counts as
        if the response itself had been classified that way.
        """

        def check(response: httpx.Response) -> httpx.Response:
            if validate is not None:
                validate(response)
            return response

        return await self._call(
            method,
            url,
            check,
            pass_statuses=pass_statuses,
            expect_json=expect_json,
            params=params,
            headers=headers,
            data=data,
            content=content,
        )

    async def get(self, url: str, **kw: Any) -> httpx.Response:
        return await self.request("GET", url, **kw)

    async def post(self, url: str, **kw: Any) -> httpx.Response:
        return await self.request("POST", url, **kw)

    async def get_json(
        self,
        url: str,
        *,
        validate_json: Callable[[Any], None] | None = None,
        validate: Callable[[httpx.Response], None] | None = None,
        **kw: Any,
    ) -> Any:
        """GET and decode JSON. Invalid JSON is `BadData`.

        A status in `pass_statuses` gives None: its body is not decoded.

        `validate_json` checks the decoded data, as `validate` does the response.
        """

        passed = kw.get("pass_statuses", ())

        def check(response: httpx.Response) -> Any:
            if validate is not None:
                validate(response)
            if response.status_code in passed:
                return None
            try:
                data = response.json()
            except ValueError:
                raise BadData(
                    f"{self.source}: invalid JSON from {response.request.url.host}",
                    source=self.source,
                    status=response.status_code,
                ) from None
            if validate_json is not None:
                validate_json(data)
            return data

        return await self._call("GET", url, check, **kw)

    async def get_parsed(self, url: str, parse: Callable[[Any], T], **kw: Any) -> T:
        """GET JSON and `parse` it inside the attempt, returning what `parse` made.

        A `SourceError` from `parse` counts as `validate_json`'s would; what a
        payload of the wrong shape makes it raise is `BadData`. A status in
        `pass_statuses` gives None, without parsing. Other arguments are
        `get_json`'s.
        """
        parsed: list[T] = []

        def validate_json(data: Any) -> None:
            try:
                parsed[:] = [parse(data)]
            except _SHAPE_ERRORS:
                raise BadData(f"{self.source}: unexpected payload", source=self.source) from None

        await self.get_json(url, validate_json=validate_json, **kw)
        return parsed[0] if parsed else None

    async def get_parsed_in_thread(self, url: str, parse: Callable[[bytes], T]) -> T:
        """GET and `parse` the body in a worker thread, inside the attempt.

        For large payloads, or a decoder of the caller's own. Errors count as
        `get_parsed`'s do: what a body of the wrong shape makes `parse` raise is
        `BadData`.
        """

        def check(response: httpx.Response) -> T:
            try:
                return parse(response.content)
            except _SHAPE_ERRORS:
                raise BadData(f"{self.source}: unexpected payload", source=self.source) from None

        return await self._call("GET", url, check, in_thread=True)

    async def _call(
        self,
        method: str,
        url: str,
        check: Callable[[httpx.Response], T],
        *,
        in_thread: bool = False,
        pass_statuses: Collection[int] = (),
        expect_json: bool = False,
        **send: Any,
    ) -> T:
        """The retry loop, run as one call on the breaker."""
        host = httpx.URL(url).host
        key = self._pace_key or host  # what the pacer knows this call by
        if self._per_second is not None and key not in self._rated_keys:
            self._pacer.set_rate(key, self._per_second)
            self._rated_keys.add(key)

        async def attempts() -> T:
            attempt = 1
            while True:
                try:
                    response = await self._send(method, url, host, key, attempt, send)
                    if response.status_code not in pass_statuses:
                        self._classify(response, expect_json)
                    return await self._checked(check, response, in_thread)
                except RETRYABLE as error:
                    wait = self._back_off(key, error, attempt)
                    if wait is None:
                        raise
                await self._sleep(wait)
                attempt += 1

        return await self._breaker.run(attempts, secrets=self._secrets)

    async def _send(
        self,
        method: str,
        url: str,
        host: str,
        key: str,
        attempt: int,
        send: Mapping[str, Any],
    ) -> httpx.Response:
        """One paced request, with transport failures mapped and one log line.

        A host paused for longer than we would wait is not called at all.
        """
        paused = self._pacer.paused_for(key)
        if paused > self._retry.max_retry_after:
            self._log(host, RateLimited.__name__, attempt)
            raise RateLimited(
                f"{self.source}: host paused", source=self.source, retry_after=paused
            )
        await self._pacer.acquire(key, self._sleep)
        token = _sending.set(self._secrets)
        try:
            response = await self._client.request(method, url, **send)
        except Exception as exc:
            error = error_for_exception(exc, source=self.source, secrets=self._secrets)
            self._log(host, type(error or exc).__name__, attempt)
            if error is None:
                raise
            # httpx's exception carries the full URL, so it is not chained.
            raise error from None
        finally:
            _sending.reset(token)
        self._log(host, response.status_code, attempt)
        return response

    def _log(self, host: str, status: object, attempt: int) -> None:
        logger.info(
            "source_request source=%s host=%s status=%s attempt=%d",
            self.source,
            host,
            status,
            attempt,
        )

    def _classify(self, response: httpx.Response, expect_json: bool) -> None:
        error = error_for_response(
            response,
            source=self.source,
            status_map=self._status_map,
            expect_json=expect_json,
            secrets=self._secrets,
            now_epoch=self._clock_epoch(),
        )
        if error is not None:
            raise error from None

    async def _checked(
        self,
        check: Callable[[httpx.Response], T],
        response: httpx.Response,
        in_thread: bool,
    ) -> T:
        """Run the caller's checks, masking and unchaining what they raise.

        A `RateLimited` that names no wait takes the response's own.
        """
        try:
            if in_thread:
                return await asyncio.to_thread(check, response)
            return check(response)
        except SourceError as error:
            error.args = tuple(redact(arg, self._secrets) for arg in error.args)
            if isinstance(error, RateLimited) and error.retry_after is None:
                error.retry_after = parse_retry_after(
                    response.headers, now_epoch=self._clock_epoch()
                )
            raise error from None

    def _back_off(self, key: str, error: SourceError, attempt: int) -> float | None:
        """The wait before retrying, or None to give up.

        Only a `RateLimited` pauses the pace key for other callers. A wait
        longer than `max_retry_after` is not waited out: the call gives up,
        and a `RateLimited` leaves the key paused (at most `MAX_PAUSE`).
        """
        rate_limited = isinstance(error, RateLimited)
        retry_after = error.retry_after
        if retry_after is not None and retry_after > self._retry.max_retry_after:
            if rate_limited:
                self._pacer.pause(key, min(retry_after, MAX_PAUSE))
            return None
        wait = self._retry.delay(attempt, retry_after, self._rng())
        if rate_limited:
            self._pacer.pause(key, wait)
        return wait if attempt < self._retry.max_attempts else None
