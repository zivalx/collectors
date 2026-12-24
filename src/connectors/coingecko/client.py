"""CoinGecko simple prices, which need no API key."""

from collections.abc import Callable, Sequence
from typing import Any, TypeVar

from pydantic import Field

from connectors.coingecko.models import CoinPrice
from connectors.common.config import BaseClientConfig
from connectors.common.exceptions import BadData, NotFound
from connectors.common.source_client import SourceClient

SOURCE = "coingecko"
PRICE_URL = "https://api.coingecko.com/api/v3/simple/price"
COIN_IDS: dict[str, str] = {
    "BTC": "bitcoin",
    "ETH": "ethereum",
    "USDT": "tether",
    "BNB": "binancecoin",
    "SOL": "solana",
    "XRP": "ripple",
    "ADA": "cardano",
    "DOGE": "dogecoin",
    "AVAX": "avalanche-2",
    "DOT": "polkadot",
    "MATIC": "matic-network",
    "LTC": "litecoin",
    "LINK": "chainlink",
    "UNI": "uniswap",
    "ATOM": "cosmos",
}
_SHAPE_ERRORS = (AttributeError, KeyError, TypeError, ValueError)

T = TypeVar("T")


def coin_id(symbol: str) -> str:
    """The CoinGecko id for a ticker symbol; an unknown one is lower-cased."""
    return COIN_IDS.get(symbol.upper(), symbol.lower())


class CoinGeckoClientConfig(BaseClientConfig):
    """HTTP settings for CoinGecko."""

    requests_per_second: float = Field(default=0.5, gt=0)
    timeout: int = Field(default=10, description="Request timeout in seconds")


def _build_http(config: CoinGeckoClientConfig, **overrides: Any) -> SourceClient:
    """The connector's SourceClient. `overrides` are for test doubles."""
    settings: dict[str, Any] = {
        "timeout": config.timeout,
        "per_second": config.requests_per_second,
    }
    return SourceClient(SOURCE, **{**settings, **overrides})


class CoinGeckoClient:
    """CoinGecko through the source guard. Errors are `SourceError`s."""

    def __init__(
        self,
        config: CoinGeckoClientConfig | None = None,
        *,
        http: SourceClient | None = None,
    ):
        self.config = config or CoinGeckoClientConfig()
        self._owns_http = http is None
        self._http = _build_http(self.config) if http is None else http

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    async def __aenter__(self) -> "CoinGeckoClient":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def get_prices(
        self, coin_ids: Sequence[str], vs_currency: str = "usd"
    ) -> dict[str, CoinPrice]:
        """Prices by coin id. Ids CoinGecko has no price for are left out."""
        wanted = list(dict.fromkeys(coin_ids))
        if not wanted:
            return {}
        currency = vs_currency.lower()
        params = {
            "ids": ",".join(wanted),
            "vs_currencies": currency,
            "include_24hr_change": "true",
            "include_24hr_vol": "true",
        }

        def parse(data: Any) -> dict[str, CoinPrice]:
            return {
                name: CoinPrice(
                    coin_id=name,
                    price=entry[currency],
                    change_24h_pct=entry.get(f"{currency}_24h_change"),
                    volume_24h=entry.get(f"{currency}_24h_vol"),
                )
                for name, entry in data.items()
                if entry.get(currency) is not None
            }

        return await self._get(PRICE_URL, params, parse)

    async def get_price(self, coin_id: str) -> CoinPrice:
        price = (await self.get_prices([coin_id])).get(coin_id)
        if price is None:
            raise NotFound(f"{SOURCE}: no price for coin", source=SOURCE)
        return price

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
