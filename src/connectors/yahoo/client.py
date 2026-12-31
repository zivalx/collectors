"""The one module that knows the Yahoo Finance hostnames and payloads."""

import asyncio
import logging
import math
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx
from pydantic import Field

from connectors.common.classify import error_for_response
from connectors.common.completeness import expect
from connectors.common.config import BaseClientConfig
from connectors.common.exceptions import (
    BadData,
    InvalidConfigError,
    NotFound,
    SourceError,
)
from connectors.common.source_client import RetryPolicy, SourceClient
from connectors.yahoo.models import (
    Bar,
    Chart,
    ChartMeta,
    FxPoint,
    Quote,
    QuoteBatch,
    ScreenerQuote,
    SearchHit,
    Split,
)
from connectors.yahoo.units import normalize_quote_currency, value_scale

logger = logging.getLogger(__name__)

SOURCE = "yahoo"  # everything read from the chart endpoint
# Their own breakers: a refusal there must not cool down charts, quotes and FX.
SCREENER_SOURCE = "yahoo_screener"
SEARCH_SOURCE = "yahoo_search"
CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
SEARCH_URL = "https://query2.finance.yahoo.com/v1/finance/search"
SCREENER_URL = "https://query2.finance.yahoo.com/v1/finance/screener/predefined/saved"
# Keep it short. On 2026-12-25 Yahoo answered a full Chrome string with HTTP 429 on
# the screener and v7 quote (200 on chart); this one got 200 on chart and screener.
DEFAULT_USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"
# Yahoo explains these in the chart body, so it is read before they are classified.
_CHART_ERROR_STATUSES = frozenset({400, 404, 422})
# What walking a payload of the wrong shape raises; pydantic errors are ValueErrors.
_SHAPE_ERRORS = (
    AttributeError,
    IndexError,
    KeyError,
    OSError,
    OverflowError,
    TypeError,
    ValueError,
)


class YahooClientConfig(BaseClientConfig):
    """HTTP settings for Yahoo Finance, which needs no credentials."""

    user_agent: str = Field(default=DEFAULT_USER_AGENT)
    requests_per_second: float = Field(default=2.0, gt=0)
    timeout: int = Field(default=10, description="Request timeout in seconds")
    max_concurrency: int = Field(default=4, ge=1, description="Quotes fetched at once")


def _build_http(config: YahooClientConfig, **overrides: Any) -> SourceClient:
    """The connector's SourceClient. `overrides` are for test doubles."""
    settings: dict[str, Any] = {
        "headers": {"User-Agent": config.user_agent},
        "timeout": config.timeout,
        "per_second": config.requests_per_second,
        "retry": RetryPolicy(max_attempts=3, base_delay=1.0),
    }
    return SourceClient(SOURCE, **{**settings, **overrides})


@dataclass(frozen=True)
class _Parsed:
    """A chart, with the unscaled values that the change is computed from."""

    chart: Chart
    price: float | None
    previous_close: float | None
    last_close: float | None
    factor: float


def _epoch(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp())


def _num(value: Any) -> float | None:
    """A finite number, or None."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _at(seq: Any, i: int) -> Any:
    if isinstance(seq, list) and i < len(seq):
        return seq[i]
    return None


def _scaled(value: float | None, factor: float) -> float | None:
    if value is None or factor == 1.0:
        return value
    return round(value * factor, 6)


def _zone(name: Any) -> tuple[str, ZoneInfo]:
    try:
        return name, ZoneInfo(name)
    except (KeyError, OSError, TypeError, ValueError):
        return "UTC", ZoneInfo("UTC")


def _splits(events: Any, tz: ZoneInfo) -> tuple[Split, ...]:
    """The chart's split events, oldest first. One that cannot be read is left out."""
    raw = events.get("splits") if isinstance(events, dict) else None
    if not isinstance(raw, dict):
        return ()
    splits: list[Split] = []
    for event in raw.values():
        try:
            numerator = _num(event["numerator"])
            denominator = _num(event["denominator"])
            if numerator is None or denominator is None or min(numerator, denominator) <= 0:
                continue
            day = datetime.fromtimestamp(event["date"], tz).date()
        except _SHAPE_ERRORS:
            continue
        splits.append(Split(day=day, ratio=numerator / denominator))
    skipped = len(raw) - len(splits)
    if skipped:
        logger.info("source_skipped_splits source=%s count=%d", SOURCE, skipped)
    return tuple(sorted(splits, key=lambda split: split.day))


def _parse_chart(symbol: str, result: Any) -> _Parsed:
    meta = result.get("meta") or {}
    tz_name, tz = _zone(meta.get("exchangeTimezoneName"))
    currency, unit_factor = normalize_quote_currency(meta.get("currency"))
    scale = value_scale(symbol)
    factor = unit_factor * scale

    indicators = result.get("indicators") or {}
    prices = (indicators.get("quote") or [{}])[0] or {}
    adjusted = ((indicators.get("adjclose") or [{}])[0] or {}).get("adjclose")

    bars: list[Bar] = []
    last_close = None
    for i, stamp in enumerate(result.get("timestamp") or []):
        close = _num(_at(prices.get("close"), i))
        if close is None:
            continue
        last_close = close
        bars.append(
            Bar(
                date=datetime.fromtimestamp(stamp, tz).date(),
                open=_scaled(_num(_at(prices.get("open"), i)), factor),
                high=_scaled(_num(_at(prices.get("high"), i)), factor),
                low=_scaled(_num(_at(prices.get("low"), i)), factor),
                close=_scaled(close, factor),
                adjclose=_scaled(_num(_at(adjusted, i)), factor),
                volume=_num(_at(prices.get("volume"), i)),
            )
        )

    price = _num(meta.get("regularMarketPrice"))
    previous = _num(meta.get("chartPreviousClose"))
    if previous is None:
        previous = _num(meta.get("previousClose"))
    market_time = _num(meta.get("regularMarketTime"))
    chart = Chart(
        symbol=symbol,
        bars=bars,
        splits=_splits(result.get("events"), tz),
        meta=ChartMeta(
            symbol=meta.get("symbol") or symbol,
            currency=currency,
            unit_factor=unit_factor,
            value_scale=scale,
            exchange_tz=tz_name,
            exchange_name=meta.get("exchangeName"),
            full_exchange_name=meta.get("fullExchangeName"),
            instrument_type=meta.get("instrumentType"),
            long_name=meta.get("longName"),
            regular_market_price=_scaled(price, factor),
            previous_close=_scaled(previous, factor),
            regular_market_time=(
                None
                if market_time is None
                else datetime.fromtimestamp(market_time, timezone.utc)
            ),
        ),
    )
    return _Parsed(chart, price, previous, last_close, factor)


def _quote(parsed: _Parsed) -> Quote:
    """The quote a chart stands for. No usable price is `BadData`, never zero."""
    price = parsed.price if parsed.price is not None else parsed.last_close
    if price is None or price <= 0:
        raise BadData(f"{SOURCE}: no price", source=SOURCE)
    previous = parsed.previous_close
    if previous is not None and previous <= 0:
        previous = None
    change = None if previous is None else round(price - previous, 6)
    meta = parsed.chart.meta
    return Quote(
        symbol=parsed.chart.symbol,
        price=_scaled(price, parsed.factor),
        previous_close=_scaled(previous, parsed.factor),
        change=_scaled(change, parsed.factor),
        change_percent=None if change is None else change / previous * 100,
        currency=meta.currency,
        unit_factor=meta.unit_factor,
        value_scale=meta.value_scale,
        market_time=meta.regular_market_time,
        exchange_tz=meta.exchange_tz,
        exchange=meta.full_exchange_name or meta.exchange_name,
    )


def _fx_rate(parsed: _Parsed) -> float:
    rate = parsed.chart.meta.regular_market_price
    if rate is None or rate <= 0:
        raise BadData(f"{SOURCE}: no FX rate", source=SOURCE)
    return rate


def _search_hits(data: Any) -> list[SearchHit]:
    quotes = data["quotes"]
    if not isinstance(quotes, list):
        raise TypeError("quotes is not a list")
    return [
        SearchHit(
            symbol=q["symbol"],
            short_name=q.get("shortname"),
            long_name=q.get("longname"),
            exchange=q.get("exchange"),
            exchange_name=q.get("exchDisp"),
            quote_type=(q.get("quoteType") or "").upper(),
            currency=q.get("currency"),
        )
        for q in quotes
        if q.get("symbol")
    ]


def _screener_quotes(data: Any) -> list[ScreenerQuote]:
    quotes = data["finance"]["result"][0]["quotes"]
    if not isinstance(quotes, list):
        raise TypeError("quotes is not a list")
    return [
        ScreenerQuote(
            symbol=q["symbol"],
            short_name=q.get("shortName"),
            change_percent=_num(q.get("regularMarketChangePercent")),
        )
        for q in quotes
        if q.get("symbol")
    ]


def _bad_payload(what: str) -> BadData:
    return BadData(f"{SOURCE}: unexpected {what} payload", source=SOURCE)


class YahooClient:
    """Yahoo Finance through the source guard. Errors are `SourceError`s."""

    def __init__(
        self,
        config: YahooClientConfig | None = None,
        *,
        http: SourceClient | None = None,
    ):
        self.config = config or YahooClientConfig()
        self._owns_http = http is None
        self._http = _build_http(self.config) if http is None else http
        # Same connection pool and pacing, so only `_http` is ever closed.
        self._screener_http = self._http.with_source(SCREENER_SOURCE)
        self._search_http = self._http.with_source(SEARCH_SOURCE)

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    async def __aenter__(self) -> "YahooClient":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def get_chart(
        self,
        symbol: str,
        *,
        start: date | None = None,
        end: date | None = None,
        range_: str | None = None,
        interval: str = "1d",
    ) -> Chart:
        """Bars and metadata, for the days from `start` to `end`, or for `range_`."""
        parsed = await self._chart(
            symbol, start=start, end=end, range_=range_, interval=interval
        )
        return parsed.chart

    async def get_quote(self, symbol: str) -> Quote:
        # A symbol without a price is not Yahoo failing, so it is judged outside
        # the guarded call and never counts on the breaker.
        return _quote(await self._chart(symbol, range_="1d"))

    async def get_quotes(self, symbols: Sequence[str]) -> QuoteBatch:
        """A quote or a failure for each symbol."""
        limit = asyncio.Semaphore(self.config.max_concurrency)

        async def one(symbol: str) -> Quote | str:
            async with limit:
                try:
                    return await self.get_quote(symbol)
                except SourceError as error:
                    return type(error).__name__

        wanted = list(dict.fromkeys(symbols))
        outcomes = dict(zip(wanted, await asyncio.gather(*map(one, wanted))))
        return QuoteBatch(
            quotes={s: o for s, o in outcomes.items() if isinstance(o, Quote)},
            failures={s: o for s, o in outcomes.items() if isinstance(o, str)},
        )

    async def get_fx_rate(self, currency: str) -> float:
        """Units of `currency` per 1 USD, now."""
        currency = currency.upper()
        if currency == "USD":
            return 1.0
        return _fx_rate(await self._chart(f"{currency}=X", range_="1d"))

    async def get_fx_history(self, currency: str, start: date, end: date) -> list[FxPoint]:
        """Daily closes of units of `currency` per 1 USD, `start` to `end` inclusive."""
        parsed = await self._chart(f"{currency.upper()}=X", start=start, end=end)
        points = [
            FxPoint(date=bar.date, rate=bar.close)
            for bar in parsed.chart.bars
            if start <= bar.date <= end and bar.close > 0
        ]
        expect(points, min_count=1, source=SOURCE, what="FX points")
        return points

    async def search(self, query: str, limit: int = 10) -> list[SearchHit]:
        """Every hit Yahoo has, of any quote type."""
        params = {"q": query, "quotesCount": limit, "newsCount": 0, "listsCount": 0}
        return await self._search_http.get_parsed(SEARCH_URL, _search_hits, params=params)

    async def screener(self, scr_id: str, count: int = 100) -> list[ScreenerQuote]:
        """The symbols of one of Yahoo's predefined screeners."""
        params = {"formatted": "false", "scrIds": scr_id, "count": count}
        return await self._screener_http.get_parsed(
            SCREENER_URL, _screener_quotes, params=params
        )

    async def _chart(
        self,
        symbol: str,
        *,
        start: date | None = None,
        end: date | None = None,
        range_: str | None = None,
        interval: str = "1d",
    ) -> _Parsed:
        """Fetch a chart, checking its shape inside the guarded call."""
        if (start is None) == (range_ is None):
            raise InvalidConfigError("give exactly one of start and range_")
        if range_ is not None and end is not None:
            raise InvalidConfigError("end goes with start, not with range_")
        params: dict[str, Any] = {"interval": interval}
        if start is None:
            params["range"] = range_
        else:
            params["period1"] = _epoch(start) - 86400
            params["period2"] = int(time.time()) if end is None else _epoch(end) + 86400
            params["events"] = "div,splits"

        parsed: list[_Parsed] = []

        def validate(response: httpx.Response) -> None:
            try:
                data = response.json()
            except ValueError:
                data = None
            chart = data.get("chart") if isinstance(data, dict) else None
            if response.status_code in _CHART_ERROR_STATUSES:
                if isinstance(chart, dict) and chart.get("error"):
                    raise NotFound(
                        f"{SOURCE}: symbol not found",
                        source=SOURCE,
                        status=response.status_code,
                    )
                raise error_for_response(response, source=SOURCE)
            if not isinstance(chart, dict):
                raise _bad_payload("chart")
            if chart.get("error") or not chart.get("result"):
                raise NotFound(f"{SOURCE}: symbol not found", source=SOURCE)
            try:
                parsed[:] = [_parse_chart(symbol, chart["result"][0])]
            except _SHAPE_ERRORS:
                raise _bad_payload("chart") from None

        await self._http.get(
            CHART_URL.format(symbol=quote(symbol, safe="=^")),
            params=params,
            pass_statuses=_CHART_ERROR_STATUSES,
            validate=validate,
        )
        return parsed[0]
