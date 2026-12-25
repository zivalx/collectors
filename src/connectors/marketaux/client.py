"""MarketAux news."""

import logging
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any

from pydantic import Field

from connectors.common.config import BaseClientConfig
from connectors.common.exceptions import BadData, RateLimited
from connectors.common.source_client import SourceClient
from connectors.marketaux.models import MarketauxArticle, MarketauxEntity

logger = logging.getLogger(__name__)

SOURCE = "marketaux"
NEWS_URL = "https://api.marketaux.com/v1/news/all"
_REQUIRED = ("url", "title", "published_at")


class MarketauxClientConfig(BaseClientConfig):
    """Credentials and HTTP settings for MarketAux."""

    api_token: str = Field(repr=False)
    requests_per_second: float = Field(default=1.0, gt=0)


def _build_http(config: MarketauxClientConfig, **overrides: Any) -> SourceClient:
    """The connector's SourceClient. `overrides` are for test doubles."""
    settings: dict[str, Any] = {
        "timeout": config.timeout,
        "per_second": config.requests_per_second,
        "secrets": [config.api_token],
        # 402 is MarketAux's "usage limit reached".
        "status_map": {402: RateLimited},
    }
    return SourceClient(SOURCE, **{**settings, **overrides})


def _entity(data: Any) -> MarketauxEntity:
    return MarketauxEntity(
        symbol=data.get("symbol"),
        name=data.get("name"),
        sentiment_score=data.get("sentiment_score"),
        match_score=data.get("match_score"),
    )


def _article(data: Any) -> MarketauxArticle:
    return MarketauxArticle(
        uuid=data.get("uuid"),
        title=data["title"],
        description=data.get("description"),
        snippet=data.get("snippet"),
        url=data["url"],
        source=data.get("source"),
        published_at=data["published_at"],
        sentiment_score=data.get("sentiment_score"),
        entities=[_entity(entity) for entity in data.get("entities") or []],
    )


def _parse(data: Any) -> tuple[list[MarketauxArticle], int]:
    """The complete articles, and how many were not."""
    items = data["data"]
    if not isinstance(items, list):
        raise TypeError("data is not a list")
    complete = [item for item in items if all(item.get(key) for key in _REQUIRED)]
    if items and not complete:  # a renamed field, not a quiet news day
        raise BadData(f"{SOURCE}: no complete articles in {len(items)}", source=SOURCE)
    return [_article(item) for item in complete], len(items) - len(complete)


def _utc(moment: datetime) -> str:
    """MarketAux's timestamp form, which is UTC. A naive `moment` is taken as UTC."""
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%S")


class MarketauxClient:
    """MarketAux through the source guard. Errors are `SourceError`s."""

    def __init__(
        self, config: MarketauxClientConfig, *, http: SourceClient | None = None
    ):
        self.config = config
        self._owns_http = http is None
        self._http = _build_http(config) if http is None else http

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    async def __aenter__(self) -> "MarketauxClient":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def get_news(
        self,
        *,
        language: str = "en",
        filter_entities: bool = True,
        limit: int = 50,
        symbols: Sequence[str] | None = None,
        published_after: datetime | None = None,
    ) -> list[MarketauxArticle]:
        """Latest news. Articles lacking a url, title or date are left out."""
        params: dict[str, Any] = {
            "api_token": self.config.api_token,
            "language": language,
            "filter_entities": "true" if filter_entities else "false",
            "limit": limit,
        }
        if symbols:
            params["symbols"] = ",".join(symbols)
        if published_after is not None:
            params["published_after"] = _utc(published_after)
        articles, skipped = await self._http.get_parsed(NEWS_URL, _parse, params=params)
        if skipped:
            logger.warning("%s skipped %d incomplete articles", SOURCE, skipped)
        return articles
