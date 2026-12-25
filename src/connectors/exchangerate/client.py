"""ExchangeRate-API: v6 with a key (which goes in the path), else the open v4."""

from typing import Any
from urllib.parse import quote as url_quote

import httpx
from pydantic import Field

from connectors.common.classify import error_for_response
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
# Refusals whose body may name the reason, which says more than the status.
_REFUSALS = frozenset({400, 401, 403, 404, 429})
_ERROR_TYPES: dict[str, type[SourceError]] = {
    "invalid-key": AuthFailed,
    "inactive-account": AuthFailed,
    "quota-reached": RateLimited,
    "unsupported-code": NotFound,
}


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


def _refusal(data: Any) -> SourceError:
    error = _ERROR_TYPES.get(str(data.get("error-type")), BadData)
    # The quota is monthly: retrying would only spend more of it.
    wait = 3600 if data.get("error-type") == "quota-reached" else None
    return error(f"{SOURCE}: request refused", source=SOURCE, retry_after=wait)


def _pair_rate(data: Any) -> float:
    if data.get("result") != "success":
        raise _refusal(data)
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
            return await self._get_pair(url)

        def parse(data: Any) -> float | None:
            value = data["rates"].get(quote)
            return None if value is None else _rate(value)

        rate = await self._http.get_parsed(LATEST_URL.format(base=base), parse)
        if rate is None:
            raise NotFound(f"{SOURCE}: currency not found", source=SOURCE)
        return rate

    async def _get_pair(self, url: str) -> float:
        """The keyed call, where an error comes with a 2xx or a 4xx status."""

        def refused(response: httpx.Response) -> None:
            if response.status_code not in _REFUSALS:
                return
            try:
                body = response.json()
            except ValueError:
                body = None
            if isinstance(body, dict) and body.get("result") == "error":
                raise _refusal(body)
            raise error_for_response(response, source=SOURCE, secrets=(self.config.api_key,))

        return await self._http.get_parsed(
            url, _pair_rate, pass_statuses=_REFUSALS, validate=refused
        )
