"""Alpha Vantage quote and US top movers.

It reports its errors in the body of a 200 response.
"""

from collections.abc import Callable
from typing import Any, TypeVar

from pydantic import Field

from connectors.alphavantage.models import AVMover, AVMovers, AVQuote
from connectors.common.config import BaseClientConfig
from connectors.common.exceptions import AuthFailed, NotFound, RateLimited
from connectors.common.source_client import SourceClient

SOURCE = "alphavantage"
QUERY_URL = "https://www.alphavantage.co/query"

T = TypeVar("T")


class AlphaVantageClientConfig(BaseClientConfig):
    """Credentials and HTTP settings for Alpha Vantage."""

    api_key: str = Field(repr=False)
    requests_per_second: float = Field(default=1 / 12, gt=0)


def _build_http(config: AlphaVantageClientConfig, **overrides: Any) -> SourceClient:
    """The connector's SourceClient. `overrides` are for test doubles."""
    settings: dict[str, Any] = {
        "timeout": config.timeout,
        "per_second": config.requests_per_second,
        "secrets": [config.api_key],
    }
    return SourceClient(SOURCE, **{**settings, **overrides})


def _percent(value: str) -> float:
    return float(value.rstrip("%"))


def _quote(symbol: str, data: Any) -> AVQuote | None:
    quote = data["Global Quote"]
    if not quote:
        return None
    return AVQuote(
        symbol=symbol,
        price=quote["05. price"],
        change=quote["09. change"],
        change_percent=_percent(quote["10. change percent"]),
    )


def _mover(item: Any) -> AVMover:
    return AVMover(
        symbol=item["ticker"],
        price=item["price"],
        change=item["change_amount"],
        change_percent=_percent(item["change_percentage"]),
        volume=item["volume"],
    )


def _movers(data: Any) -> AVMovers:
    return AVMovers(
        gainers=[_mover(item) for item in data["top_gainers"]],
        losers=[_mover(item) for item in data["top_losers"]],
    )


class AlphaVantageClient:
    """Alpha Vantage through the source guard. Errors are `SourceError`s."""

    def __init__(self, config: AlphaVantageClientConfig, *, http: SourceClient | None = None):
        self.config = config
        self._owns_http = http is None
        self._http = _build_http(config) if http is None else http

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    async def __aenter__(self) -> "AlphaVantageClient":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def get_quote(self, symbol: str) -> AVQuote:
        return await self._query(
            {"function": "GLOBAL_QUOTE", "symbol": symbol},
            lambda data: _quote(symbol, data),
        )

    async def get_top_movers(self) -> AVMovers:
        """The US market's top gainers and losers, from one request."""
        return await self._query({"function": "TOP_GAINERS_LOSERS"}, _movers)

    async def _query(self, params: dict[str, Any], parse: Callable[[Any], T | None]) -> T:
        def checked(data: Any) -> T | None:
            # The note can quote the key back, so its text is not repeated.
            # "Information" is the daily quota: retrying would only spend more of it.
            for field, wait in (("Information", 3600), ("Note", 60)):
                if data.get(field):
                    raise RateLimited(f"{SOURCE}: rate limited", source=SOURCE, retry_after=wait)
            message = data.get("Error Message")
            if message:
                if "apikey" in str(message).lower():
                    raise AuthFailed(f"{SOURCE}: API key refused", source=SOURCE)
                return None
            return parse(data)

        params = {**params, "apikey": self.config.api_key}
        found = await self._http.get_parsed(QUERY_URL, checked, params=params)
        if found is None:
            raise NotFound(f"{SOURCE}: no data", source=SOURCE)
        return found
