"""Records the Alpha Vantage connector returns. Changes are in percent."""

from pydantic import BaseModel, ConfigDict


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True)


class AVQuote(_Record):
    symbol: str
    price: float
    change: float
    change_percent: float


class AVMover(_Record):
    symbol: str
    price: float
    change: float
    change_percent: float
    volume: int


class AVMovers(_Record):
    gainers: list[AVMover]
    losers: list[AVMover]
