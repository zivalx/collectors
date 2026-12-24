"""CNN Fear & Greed Index (stock market sentiment)."""

from typing import Any

from pydantic import Field

from connectors.common.config import BaseClientConfig
from connectors.common.exceptions import Blocked
from connectors.common.source_client import SourceClient
from connectors.fear_greed.models import FearGreedReading

SOURCE = "cnn_fear_greed"
INDEX_URL = "https://production.dataviz.cnn.io/index/fearandgreed/graphdata"
# CNN refuses clients that do not look like a browser (418/403).
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.cnn.com/markets/fear-and-greed",
    "Origin": "https://www.cnn.com",
}


class CnnFearGreedConfig(BaseClientConfig):
    """HTTP settings for CNN's index."""

    requests_per_second: float = Field(default=1.0, gt=0)


def _build_http(config: CnnFearGreedConfig, **overrides: Any) -> SourceClient:
    """The connector's SourceClient. `overrides` are for test doubles."""
    settings: dict[str, Any] = {
        "headers": BROWSER_HEADERS,
        "timeout": config.timeout,
        "per_second": config.requests_per_second,
        "status_map": {418: Blocked},
    }
    return SourceClient(SOURCE, **{**settings, **overrides})


def _parse(data: Any) -> FearGreedReading:
    block = data["fear_and_greed"]
    score = float(block["score"])
    previous = block.get("previous_close")
    if previous is not None:
        previous = float(previous)
    return FearGreedReading(
        value=round(score, 2),
        rating=block.get("rating"),
        previous_value=previous,
        change=None if previous is None else round(score - previous, 2),
    )


class CnnFearGreedClient:
    """CNN Fear & Greed through the source guard. Errors are `SourceError`s."""

    def __init__(
        self, config: CnnFearGreedConfig | None = None, *, http: SourceClient | None = None
    ):
        self.config = config or CnnFearGreedConfig()
        self._owns_http = http is None
        self._http = _build_http(self.config) if http is None else http

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    async def __aenter__(self) -> "CnnFearGreedClient":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def get_index(self) -> FearGreedReading:
        return await self._http.get_parsed(INDEX_URL, _parse)
