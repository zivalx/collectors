"""Records the Polygon connector returns."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True)


class DailyAgg(_Record):
    symbol: str
    open: float
    high: float
    low: float
    close: float
    volume: float
    timestamp: datetime


class DayBar(_Record):
    """One day of a snapshot; Polygon leaves out what it does not have."""

    open: float | None
    high: float | None
    low: float | None
    close: float | None
    volume: float | None


class TickerSnapshot(_Record):
    symbol: str
    day: DayBar
    prev_day: DayBar
    updated: datetime | None
