"""Records the Yahoo connector returns.

Prices are in major currency units, and yields in percent: `unit_factor` and
`value_scale` say what the raw values were multiplied by. `BulkCloses` is the
exception; see it.
"""

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True)


class Bar(_Record):
    date: date  # in the exchange's time zone
    open: float | None
    high: float | None
    low: float | None
    close: float
    adjclose: float | None
    volume: float | None


class ChartMeta(_Record):
    symbol: str
    currency: str | None
    unit_factor: float
    value_scale: float
    exchange_tz: str
    exchange_name: str | None
    full_exchange_name: str | None
    instrument_type: str | None
    long_name: str | None
    regular_market_price: float | None
    previous_close: float | None
    regular_market_time: datetime | None


class Split(_Record):
    day: date  # in the exchange's time zone
    ratio: float  # new shares for each old one: 2:1 is 2.0, 1:8 is 0.125


class Chart(_Record):
    symbol: str
    meta: ChartMeta
    bars: list[Bar]
    # Asked for, and so reported, only when the chart is read from a `start` day.
    splits: tuple[Split, ...] = ()


class Quote(_Record):
    symbol: str
    price: float
    previous_close: float | None
    change: float | None
    change_percent: float | None
    currency: str | None
    unit_factor: float
    value_scale: float
    market_time: datetime | None
    exchange_tz: str | None
    exchange: str | None


class QuoteBatch(_Record):
    quotes: dict[str, Quote]
    failures: dict[str, str]  # symbol -> error class name


class FxPoint(_Record):
    date: date
    rate: float  # units of the currency per 1 USD


class SearchHit(_Record):
    symbol: str
    short_name: str | None
    long_name: str | None
    exchange: str | None
    exchange_name: str | None
    quote_type: str
    currency: str | None


class ScreenerQuote(_Record):
    symbol: str
    short_name: str | None
    change_percent: float | None


class BulkCloses(_Record):
    """Closes exactly as yfinance gives them: no currency unit or yield scaling."""

    closes: dict[str, dict[date, float]]
    missing: list[str]
