"""Per-host request pacing, shared by every client in the process."""

import threading
import time
from collections.abc import Awaitable, Callable

MAX_PAUSE = 300.0


class HostPacer:
    """Spaces calls to each host and honours pauses the host asked for.

    The lock is a `threading.Lock` held only around bookkeeping, never across
    an await, so one pacer works across event loops and threads.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._interval: dict[str, float] = {}
        self._next_at: dict[str, float] = {}
        self._paused_until: dict[str, float] = {}

    def set_rate(self, host: str, per_second: float) -> None:
        """Limit `host` to `per_second` calls. The lowest rate ever set wins."""
        if not per_second > 0:
            raise ValueError(f"per_second must be positive, got {per_second}")
        with self._lock:
            self._interval[host] = max(self._interval.get(host, 0.0), 1.0 / per_second)

    async def acquire(self, host: str, sleep: Callable[[float], Awaitable[None]]) -> None:
        """Wait until `host` may be called, then book the slot."""
        # The slot is booked only once it is free, so a pause that arrives
        # during a sleep is seen on the next pass.
        while True:
            with self._lock:
                now = self._clock()
                ready_at = max(
                    self._next_at.get(host, now), self._paused_until.get(host, now)
                )
                if now >= ready_at:
                    self._next_at[host] = now + self._interval.get(host, 0.0)
                    return
                wait = ready_at - now
            await sleep(wait)

    def paused_for(self, host: str) -> float:
        """Seconds of pause left on `host`, 0.0 if none."""
        with self._lock:
            now = self._clock()
            return max(self._paused_until.get(host, now) - now, 0.0)

    def pause(self, host: str, seconds: float) -> None:
        """Hold all calls to `host`, at most `MAX_PAUSE`; never shortens a pause."""
        with self._lock:
            until = self._clock() + min(seconds, MAX_PAUSE)
            self._paused_until[host] = max(self._paused_until.get(host, until), until)
