"""Records the MarketAux connector returns. Sentiment scores are as sent."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True)


class MarketauxEntity(_Record):
    symbol: str | None
    name: str | None
    sentiment_score: float | None
    match_score: float | None


class MarketauxArticle(_Record):
    uuid: str | None
    title: str
    description: str | None
    snippet: str | None
    url: str
    source: str | None
    published_at: datetime
    sentiment_score: float | None
    entities: list[MarketauxEntity]
