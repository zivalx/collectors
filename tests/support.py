"""Shared helpers for tests that must not touch the network or real time."""

import json
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

_FIXTURES = Path(__file__).parent / "fixtures"


class FakeClock:
    """A monotonic clock and a wall clock that move only when told to."""

    def __init__(
        self,
        start: float = 1000.0,
        wall: datetime = datetime(2026, 12, 24, 12, tzinfo=timezone.utc),
    ):
        self._monotonic = start
        self._wall = wall

    def monotonic(self) -> float:
        return self._monotonic

    def now(self) -> datetime:
        return self._wall

    def epoch(self) -> float:
        return self._wall.timestamp()

    def advance(self, seconds: float) -> None:
        self._monotonic += seconds
        self._wall += timedelta(seconds=seconds)


class RecordingSleep:
    """Stands in for `asyncio.sleep`: records each wait and advances the clock."""

    def __init__(self, clock: FakeClock):
        self._clock = clock
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)
        self._clock.advance(seconds)


def mock_transport(
    handler: Callable[[httpx.Request], httpx.Response],
) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


def fixture_bytes(rel: str) -> bytes:
    return (_FIXTURES / rel).read_bytes()


def fixture_json(rel: str) -> Any:
    return json.loads(fixture_bytes(rel))
