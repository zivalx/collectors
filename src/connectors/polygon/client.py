"""Polygon.io previous close, ticker snapshot and movers."""

from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any, Literal, TypeVar
from urllib.parse import quote

from pydantic import Field

from connectors.common.config import BaseClientConfig
from connectors.common.exceptions import BadData, InvalidConfigError, NotFound
from connectors.common.source_client import SourceClient
from connectors.polygon.models import DailyAgg, DayBar, TickerSnapshot

SOURCE = "polygon"
BASE_URL = "https://api.polygon.io"
SNAPSHOT_URL = BASE_URL + "/v2/snapshot/locale/us/markets/stocks"
_SHAPE_ERRORS = (
    AttributeError,
    IndexError,
    KeyError,
    OSError,
    OverflowError,
    TypeError,
    ValueError,
)

T = TypeVar("T")


class PolygonClientConfig(BaseClientConfig):
    """Credentials and HTTP settings for Polygon."""

    api_key: str = Field(repr=False)
    requests_per_second: float = Field(default=5 / 60, gt=0)


def _build_http(config: PolygonClientConfig, **overrides: Any) -> SourceClient:
    """The connector's SourceClient. `overrides` are for test doubles."""
    settings: dict[str, Any] = {
        "timeout": config.timeout,
        "per_second": config.requests_per_second,
        "secrets": [config.api_key],
    }
    return SourceClient(SOURCE, **{**settings, **overrides})


def _bar(data: Any) -> DayBar:
    return DayBar(
        open=data.get("o"),
        high=data.get("h"),
        low=data.get("l"),
        close=data.get("c"),
        volume=data.get("v"),
    )


def _snapshot(ticker: Any) -> TickerSnapshot:
    updated = ticker.get("updated")  # Unix nanoseconds
    return TickerSnapshot(
        symbol=ticker["ticker"],
        day=_bar(ticker.get("day") or {}),
        prev_day=_bar(ticker.get("prevDay") or {}),
        updated=datetime.fromtimestamp(updated / 1e9, timezone.utc) if updated else None,
    )


def _not_found() -> NotFound:
    return NotFound(f"{SOURCE}: no data", source=SOURCE)


class PolygonClient:
    """Polygon through the source guard. Errors are `SourceError`s."""

    def __init__(self, config: PolygonClientConfig, *, http: SourceClient | None = None):
        self.config = config
        self._owns_http = http is None
        self._http = _build_http(config) if http is None else http

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    async def __aenter__(self) -> "PolygonClient":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def get_previous_close(self, symbol: str) -> DailyAgg:
        def parse(data: Any) -> DailyAgg | None:
            if data.get("status") != "OK" or not data.get("results"):
                return None
            bar = data["results"][0]
            return DailyAgg(
                symbol=symbol,
                open=bar["o"],
                high=bar["h"],
                low=bar["l"],
                close=bar["c"],
                volume=bar["v"],
                timestamp=datetime.fromtimestamp(bar["t"] / 1000, timezone.utc),
            )

        url = f"{BASE_URL}/v2/aggs/ticker/{quote(symbol, safe=':')}/prev"
        agg = await self._get(url, self._params(), parse)
        if agg is None:
            raise _not_found()
        return agg

    async def get_snapshot(self, symbol: str) -> TickerSnapshot:
        def parse(data: Any) -> TickerSnapshot | None:
            if data.get("status") != "OK" or not data.get("ticker"):
                return None
            return _snapshot(data["ticker"])

        url = f"{SNAPSHOT_URL}/tickers/{quote(symbol, safe=':')}"
        snapshot = await self._get(url, self._params(), parse)
        if snapshot is None:
            raise _not_found()
        return snapshot

    async def get_movers(self, direction: Literal["gainers", "losers"]) -> list[TickerSnapshot]:
        if direction not in ("gainers", "losers"):
            raise InvalidConfigError("direction is gainers or losers")

        def parse(data: Any) -> list[TickerSnapshot] | None:
            if data.get("status") != "OK":
                return None
            return [_snapshot(t) for t in data.get("tickers") or [] if t.get("ticker")]

        movers = await self._get(f"{SNAPSHOT_URL}/{direction}", self._params(), parse)
        if movers is None:
            raise _not_found()
        return movers

    def _params(self) -> dict[str, Any]:
        return {"apiKey": self.config.api_key}

    async def _get(self, url: str, params: dict[str, Any] | None, parse: Callable[[Any], T]) -> T:
        """GET `url`, parsing inside the guarded call so the breaker sees failures."""
        parsed: list[T] = []

        def validate(data: Any) -> None:
            try:
                parsed[:] = [parse(data)]
            except _SHAPE_ERRORS:
                raise BadData(f"{SOURCE}: unexpected payload", source=SOURCE) from None

        await self._http.get_json(url, params=params, validate_json=validate)
        return parsed[0]
