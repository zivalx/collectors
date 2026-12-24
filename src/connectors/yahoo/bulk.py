"""Daily closes for many symbols at once, through yfinance (the `yahoo-bulk` extra)."""

import asyncio
import logging
from collections.abc import Sequence
from datetime import date

from connectors.common.exceptions import (
    InvalidConfigError,
    RateLimited,
    SourceCoolingDown,
    SourceDown,
    SourceError,
)
from connectors.common.guard import guarded
from connectors.common.redact import redact
from connectors.yahoo.models import BulkCloses

logger = logging.getLogger(__name__)


def _classify(exc: BaseException) -> SourceError | None:
    # Matched by name, so that yfinance is imported only where it downloads.
    if type(exc).__name__ == "YFRateLimitError":
        return RateLimited("yahoo: rate limited", source="yahoo")
    return None


def _import_extra() -> tuple:
    """(pandas, yfinance), or InvalidConfigError if the extra is not installed."""
    try:
        import pandas as pd
        import yfinance as yf
    except ImportError:
        raise InvalidConfigError("install connectors[yahoo-bulk]") from None
    return pd, yf


def _download_chunk(symbols: list[str], period: str) -> dict[str, dict[date, float]]:
    """Blocking. Symbols without any close are left out."""
    pd, yf = _import_extra()

    data = yf.download(
        symbols,
        period=period,
        interval="1d",
        group_by="ticker",
        progress=False,
        threads=True,
        auto_adjust=False,
    )

    frames = {}
    if isinstance(data.columns, pd.MultiIndex):
        tickers = set(data.columns.get_level_values(0))
        for symbol in symbols:
            # yfinance upper-cases the tickers it is given.
            ticker = symbol if symbol in tickers else symbol.upper()
            if ticker in tickers:
                frames[symbol] = data[ticker]
    elif len(symbols) == 1:
        frames[symbols[0]] = data

    closes: dict[str, dict[date, float]] = {}
    for symbol, frame in frames.items():
        if "Close" not in frame:
            continue
        series = frame["Close"].dropna()
        if not series.empty:
            closes[symbol] = {day.date(): float(value) for day, value in series.items()}
    return closes


async def download_closes(
    symbols: Sequence[str], *, period: str = "1y", chunk_size: int = 100
) -> BulkCloses:
    """Closes for each symbol, fetched `chunk_size` symbols at a time.

    A rate limit or a cooling-down source stops the run. Any other failure costs
    only its own chunk.
    """
    if chunk_size < 1:
        raise InvalidConfigError("chunk_size must be at least 1")
    wanted = list(dict.fromkeys(symbols))
    if wanted:
        # Before the guard: a missing extra is not the source's doing.
        await asyncio.to_thread(_import_extra)
    closes: dict[str, dict[date, float]] = {}
    for start in range(0, len(wanted), chunk_size):
        chunk = wanted[start : start + chunk_size]
        try:
            closes.update(
                await guarded(
                    "yahoo",
                    lambda: asyncio.to_thread(_download_chunk, chunk, period),
                    classify=_classify,
                )
            )
        except (RateLimited, SourceCoolingDown, InvalidConfigError):
            raise
        except Exception as exc:
            logger.warning(
                "bulk_download source=yahoo symbols=%d failed: %s: %s",
                len(chunk),
                type(exc).__name__,
                redact(exc),
            )
    if wanted and not closes:
        raise SourceDown("yahoo: no price data for any symbol", source="yahoo")
    return BulkCloses(closes=closes, missing=[s for s in wanted if s not in closes])
