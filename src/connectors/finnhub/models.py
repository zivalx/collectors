"""Records the Finnhub connector returns."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True)


class FinnhubQuote(_Record):
    symbol: str
    price: float
    change: float | None
    change_percent: float | None
    high: float | None
    low: float | None
    open: float | None
    previous_close: float | None
    timestamp: datetime
