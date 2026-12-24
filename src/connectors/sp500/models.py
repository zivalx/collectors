"""Records the S&P 500 connector returns."""

from pydantic import BaseModel, ConfigDict


class Constituent(BaseModel):
    model_config = ConfigDict(frozen=True)

    symbol: str  # Yahoo's form: BRK-B
    wiki_symbol: str  # as Wikipedia writes it: BRK.B
    name: str
    sector: str | None
