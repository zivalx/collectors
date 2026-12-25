"""The process-wide breakers and pacer that every source call goes through."""

import logging
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from typing import TypeVar

from .breaker import BreakerPolicy, CircuitBreaker, utc_now
from .classify import error_for_exception
from .exceptions import SourceError
from .pacing import HostPacer
from .redact import redact
from .status import InMemoryStatusStore, SourceStatus, StatusStore

logger = logging.getLogger(__name__)

T = TypeVar("T")

_store: StatusStore = InMemoryStatusStore()
_policy = BreakerPolicy()
_now: Callable[[], datetime] = utc_now
_pacer = HostPacer()
_breakers: dict[str, CircuitBreaker] = {}


def configure(
    *,
    store: StatusStore | None = None,
    policy: BreakerPolicy | None = None,
    now: Callable[[], datetime] | None = None,
) -> None:
    """Replace what is given. Breakers are rebuilt with it on next use."""
    global _store, _policy, _now
    _store = _store if store is None else store
    _policy = _policy if policy is None else policy
    _now = _now if now is None else now
    _breakers.clear()


def reset_registry() -> None:
    """Back to the defaults, with no breakers and a fresh pacer."""
    global _pacer
    configure(store=InMemoryStatusStore(), policy=BreakerPolicy(), now=utc_now)
    _pacer = HostPacer()


def breaker_for(source: str) -> CircuitBreaker:
    breaker = _breakers.get(source)
    if breaker is None:
        # setdefault is atomic, so two threads cannot end up with two breakers.
        breaker = _breakers.setdefault(
            source, CircuitBreaker(source, store=_store, policy=_policy, now=_now)
        )
    return breaker


def default_pacer() -> HostPacer:
    return _pacer


async def source_statuses() -> list[SourceStatus]:
    """Every source in the store or used by this process, sorted by name."""
    try:
        stored = await _store.load_all()
    except Exception as exc:
        logger.warning("could not load statuses: %s", redact(exc))
        stored = []
    statuses = {status.source: status.refreshed(_now()) for status in stored}
    for source, breaker in list(_breakers.items()):
        statuses[source] = await breaker.status()
    return [statuses[source] for source in sorted(statuses)]


async def guarded(
    source: str,
    call: Callable[[], Awaitable[T]],
    *,
    classify: Callable[[BaseException], SourceError | None] | None = None,
    secrets: Sequence[str] = (),
) -> T:
    """Run a third-party library's call under the source's breaker.

    Its exceptions are mapped by `classify`, then `error_for_exception`. One that
    neither recognises is a bug, not the source's fault, and passes unchanged.
    """

    async def attempt() -> T:
        try:
            return await call()
        except Exception as exc:
            mapped = None
            if classify is not None and not isinstance(exc, SourceError):
                mapped = classify(exc)
                if mapped is not None:
                    # It was likely built from the original's text.
                    mapped.args = tuple(redact(arg, secrets) for arg in mapped.args)
            if mapped is None:
                mapped = error_for_exception(exc, source=source, secrets=secrets)
            if mapped is None:
                raise
            # The original may carry a secret, so it is not printed with ours.
            raise mapped from None

    return await breaker_for(source).run(attempt, secrets=secrets)
