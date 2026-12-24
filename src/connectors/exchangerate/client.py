"""ExchangeRate-API: v6 with a key (which goes in the path), else the open v4."""

from collections.abc import Callable
from typing import Any, TypeVar
from urllib.parse import quote as url_quote

from pydantic import Field

from connectors.common.config import BaseClientConfig
from connectors.common.exceptions import (
    AuthFailed,
    BadData,
    NotFound,
    RateLimited,
    SourceError,
)
from connectors.common.source_client import SourceClient

SOURCE = "exchangerate"
PAIR_URL = "https://v6.exchangerate-api.com/v6/{key}/pair/{base}/{quote}"
LATEST_URL = "https://api.exchangerate-api.com/v4/latest/{base}"
_ERROR_TYPES: dict[str, type[SourceError]] = {
    "invalid-key": AuthFailed,
    "inactive-account": AuthFailed,
    "quota-reached": RateLimited,
    "unsupported-code": NotFound,
}
_SHAPE_ERRORS = (AttributeError, KeyError, TypeError, ValueError)

T = TypeVar("T")


class ExchangeRateClientConfig(BaseClientConfig):
    """Credentials and HTTP settings for ExchangeRate-API. The key is optional."""

    api_key: str | None = Field(default=None, repr=False)
    requests_per_second: float = Field(default=1.0, gt=0)


def _build_http(config: ExchangeRateClientConfig, **overrides: Any) -> SourceClient:
    """The connector's SourceClient. `overrides` are for test doubles."""
    settings: dict[str, Any] = {
        "timeout": config.timeout,
        "per_second": config.requests_per_second,
        "secrets": [config.api_key] if config.api_key else [],
    }
    return SourceClient(SOURCE, **{**settings, **overrides})


def _rate(value: Any) -> float:
    rate = float(value)
    if not 0 < rate < float("inf"):
        raise ValueError("not a rate")
    return rate


def _pair_rate(data: Any) -> float:
    if data.get("result") != "success":
        kind = data.get("error-type")
        error = _ERROR_TYPES.get(kind, BadData)
        raise error(f"{SOURCE}: request refused", source=SOURCE)
    return _rate(data["conversion_rate"])


class ExchangeRateClient:
    """ExchangeRate-API through the source guard. Errors are `SourceError`s."""

    def __init__(
        self,
        config: ExchangeRateClientConfig | None = None,
        *,
        http: SourceClient | None = None,
    ):
        self.config = config or ExchangeRateClientConfig()
        self._owns_http = http is None
        self._http = _build_http(self.config) if http is None else http

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    async def __aenter__(self) -> "ExchangeRateClient":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def get_rate(self, base: str, quote: str) -> float:
        """Units of `quote` per 1 `base`."""
        base = url_quote(base.upper(), safe="")
        quote = quote.upper()
        if self.config.api_key:
            url = PAIR_URL.format(
                key=self.config.api_key, base=base, quote=url_quote(quote, safe="")
            )
            return await self._get(url, None, _pair_rate)

        def parse(data: Any) -> float | None:
            value = data["rates"].get(quote)
            return None if value is None else _rate(value)

        rate = await self._get(LATEST_URL.format(base=base), None, parse)
        if rate is None:
            raise NotFound(f"{SOURCE}: currency not found", source=SOURCE)
        return rate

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
