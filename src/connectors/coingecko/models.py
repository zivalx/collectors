"""Records the CoinGecko connector returns."""

from pydantic import BaseModel, ConfigDict


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True)


class CoinPrice(_Record):
    coin_id: str
    price: float
    change_24h_pct: float | None
    volume_24h: float | None
