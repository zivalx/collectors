"""Stop calling a source that keeps failing, and let it back in one probe at a time."""

import logging
import threading
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import TypeVar

from .exceptions import NotFound, SourceCoolingDown, SourceError
from .redact import redact
from .status import SourceStatus, StatusStore

logger = logging.getLogger(__name__)

T = TypeVar("T")

_MAX_ERROR_LENGTH = 300


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class BreakerPolicy:
    failure_threshold: int = 5
    base_cooldown: float = 60.0
    factor: float = 2.0
    max_cooldown: float = 6 * 3600.0
    persist_success_every: float = 60.0
    refresh_every: float = 30.0

    def cooldown(self, failures: int, retry_after: float | None) -> float:
        """Seconds to stay away after `failures` in a row, at or over the threshold."""
        try:
            backoff = self.base_cooldown * self.factor ** (failures - self.failure_threshold)
        except OverflowError:
            backoff = self.max_cooldown
        return min(max(backoff, retry_after or 0), self.max_cooldown)


class CircuitBreaker:
    """The breaker for one source.

    Store errors are logged and swallowed: keeping status must never break the
    call it describes. The lock is a `threading.Lock` held only around in-memory
    bookkeeping, never across an await, so one breaker works across event loops
    and threads.
    """

    def __init__(
        self,
        source: str,
        *,
        store: StatusStore,
        policy: BreakerPolicy = BreakerPolicy(),
        now: Callable[[], datetime] = utc_now,
    ):
        self.source = source
        self._store = store
        self._policy = policy
        self._now = now
        self._status = SourceStatus(source)
        self._synced_at: datetime | None = None
        self._saved_at: datetime | None = None
        self._unsaved = False  # the last save failed, so the store is behind us
        self._revision = 0  # bumped on every local change
        self._lock = threading.Lock()
        self._probing = False

    async def before_call(self) -> bool:
        """Raise `SourceCoolingDown`, or say whether this call is the half-open probe.

        Only `run` releases the probe flag, so calls must go through `run`.
        """
        await self._sync()
        now = self._now()
        with self._lock:
            until = self._status.cooldown_until
            if until is None:
                return False
            if now < until or self._probing:
                raise SourceCoolingDown(self.source, until)
            self._probing = True
            return True

    async def record_success(self) -> None:
        await self._sync()
        now = self._now()
        with self._lock:
            changes = {"last_success_at": now}
            changed = False
            until = self._status.cooldown_until
            # During a cool-down this call was in flight before the breaker
            # opened, so it does not close it. The probe runs after `until`.
            if until is None or until <= now:
                changed = self._status.consecutive_failures > 0 or until is not None
                changes.update(consecutive_failures=0, cooldown_until=None)
            self._update(now, **changes)
        interval = timedelta(seconds=self._policy.persist_success_every)
        if changed or self._saved_at is None or now - self._saved_at >= interval:
            await self._save()

    async def record_failure(
        self, error: BaseException, *, secrets: Sequence[str] = ()
    ) -> None:
        if isinstance(error, NotFound):  # the source answered
            await self.record_success()
            return
        await self._sync()
        now = self._now()
        last_error = redact(str(error), secrets)[:_MAX_ERROR_LENGTH]
        with self._lock:
            changes = {
                "last_failure_class": type(error).__name__,
                "last_failure_at": now,
                "last_error": last_error,
            }
            if isinstance(error, SourceError) and error.trips_breaker:
                changes.update(self._penalty(now, error.retry_after))
            self._update(now, **changes)
        await self._save()

    def _penalty(self, now: datetime, retry_after: float | None) -> dict:
        """What a failure that counts changes. Call with the lock held."""
        until = self._status.cooldown_until
        if until is not None and until > now:
            # A call that was already in flight when the breaker opened. It is
            # not a new strike, but it may ask for a longer wait.
            wait = min(retry_after or 0, self._policy.max_cooldown)
            return {"cooldown_until": max(until, now + timedelta(seconds=wait))}
        failures = self._status.consecutive_failures + 1
        changes = {"consecutive_failures": failures}
        if failures >= self._policy.failure_threshold:
            seconds = self._policy.cooldown(failures, retry_after)
            changes["cooldown_until"] = now + timedelta(seconds=seconds)
        return changes

    async def run(
        self, fn: Callable[[], Awaitable[T]], *, secrets: Sequence[str] = ()
    ) -> T:
        """Call `fn` unless the source is cooling down, and record how it went.

        Cancellation and other non-`Exception` exits say nothing about the source.
        `secrets` are masked in the recorded error.
        """
        probe = await self.before_call()
        try:
            try:
                result = await fn()
            except Exception as exc:
                await self.record_failure(exc, secrets=secrets)
                raise
            await self.record_success()
            return result
        finally:
            if probe:
                with self._lock:
                    self._probing = False

    async def status(self) -> SourceStatus:
        await self._sync()
        return self._status.refreshed(self._now())

    def _update(self, now: datetime, **changes) -> None:
        """Apply `changes`. Call with the lock held."""
        self._status = replace(self._status, **changes).refreshed(now)
        self._revision += 1

    async def _sync(self) -> None:
        """Pick up what other processes wrote, at most every `refresh_every`."""
        now = self._now()
        interval = timedelta(seconds=self._policy.refresh_every)
        if self._synced_at is not None and now - self._synced_at < interval:
            return
        if self._unsaved:
            # Loading now would replace our state with an older one.
            self._synced_at = now
            await self._save()
            return
        revision = self._revision
        try:
            stored = await self._store.load(self.source)
        except Exception as exc:
            logger.warning("%s: could not load status: %s", self.source, redact(exc))
            stored = None
        self._synced_at = now
        # A change recorded while we were loading is newer than what we loaded.
        with self._lock:
            if stored is not None and revision == self._revision:
                self._status = stored

    async def _save(self) -> None:
        try:
            await self._store.save(self._status)
        except Exception as exc:
            logger.warning("%s: could not save status: %s", self.source, redact(exc))
            self._unsaved = True
        else:
            self._unsaved = False
            self._saved_at = self._now()
