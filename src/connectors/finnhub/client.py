"""Finnhub stock quotes."""

from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any, TypeVar

from pydantic import Field

from connectors.common.config import BaseClientConfig
from connectors.common.exceptions import BadData, NotFound
from connectors.common.source_client import SourceClient
from connectors.finnhub.models import FinnhubQuote

SOURCE = "finnhub"
QUOTE_URL = "https://finnhub.io/api/v1/quote"
_SHAPE_ERRORS = (
    AttributeError,
    KeyError,
    OSError,
    OverflowError,
    TypeError,
    ValueError,
)

T = TypeVar("T")


class FinnhubClientConfig(BaseClientConfig):
    """Credentials and HTTP settings for Finnhub."""

    api_key: str = Field(repr=False)
    requests_per_second: float = Field(default=1.0, gt=0)


def _build_http(config: FinnhubClientConfig, **overrides: Any) -> SourceClient:
    """The connector's SourceClient. `overrides` are for test doubles."""
    settings: dict[str, Any] = {
        "timeout": config.timeout,
        "per_second": config.requests_per_second,
        "secrets": [config.api_key],
    }
    return SourceClient(SOURCE, **{**settings, **overrides})


class FinnhubClient:
    """Finnhub through the source guard. Errors are `SourceError`s."""

    def __init__(self, config: FinnhubClientConfig, *, http: SourceClient | None = None):
        self.config = config
        self._owns_http = http is None
        self._http = _build_http(config) if http is None else http

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    async def __aenter__(self) -> "FinnhubClient":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def get_quote(self, symbol: str) -> FinnhubQuote:
        def parse(data: Any) -> FinnhubQuote | None:
            # Finnhub answers zeros, not an error, for a symbol it does not know.
            if not data.get("c"):
                return None
            return FinnhubQuote(
                symbol=symbol,
                price=data["c"],
                change=data.get("d"),
                change_percent=data.get("dp"),
                high=data.get("h"),
                low=data.get("l"),
                open=data.get("o"),
                previous_close=data.get("pc"),
                timestamp=datetime.fromtimestamp(data["t"], timezone.utc),
            )

        params = {"symbol": symbol, "token": self.config.api_key}
        found = await self._get(QUOTE_URL, params, parse)
        if found is None:
            raise NotFound(f"{SOURCE}: no quote", source=SOURCE)
        return found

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
