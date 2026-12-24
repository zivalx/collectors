"""alternative.me Crypto Fear & Greed Index. No key needed."""

from typing import Any

from pydantic import Field

from connectors.common.config import BaseClientConfig
from connectors.common.source_client import SourceClient
from connectors.fear_greed.models import FearGreedReading

SOURCE = "alternative_me"
INDEX_URL = "https://api.alternative.me/fng/"


class AlternativeMeConfig(BaseClientConfig):
    """HTTP settings for alternative.me."""

    requests_per_second: float = Field(default=1.0, gt=0)


def _build_http(config: AlternativeMeConfig, **overrides: Any) -> SourceClient:
    """The connector's SourceClient. `overrides` are for test doubles."""
    settings: dict[str, Any] = {
        "timeout": config.timeout,
        "per_second": config.requests_per_second,
    }
    return SourceClient(SOURCE, **{**settings, **overrides})


def _parse(data: Any) -> FearGreedReading:
    # Newest first: today, then yesterday.
    entries = data["data"]
    today = entries[0]
    value = float(today["value"])
    previous = float(entries[1]["value"]) if len(entries) > 1 else None
    return FearGreedReading(
        value=value,
        rating=today.get("value_classification"),
        previous_value=previous,
        change=None if previous is None else round(value - previous, 2),
    )


class AlternativeMeClient:
    """alternative.me through the source guard. Errors are `SourceError`s."""

    def __init__(
        self,
        config: AlternativeMeConfig | None = None,
        *,
        http: SourceClient | None = None,
    ):
        self.config = config or AlternativeMeConfig()
        self._owns_http = http is None
        self._http = _build_http(self.config) if http is None else http

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    async def __aenter__(self) -> "AlternativeMeClient":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def get_index(self) -> FearGreedReading:
        return await self._http.get_parsed(INDEX_URL, _parse, params={"limit": 2})
