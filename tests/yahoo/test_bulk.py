"""Bulk closes: chunking, failures, and the yfinance frame conversion."""

import sys
import types
from datetime import date

import pytest

from connectors.common import guard
from connectors.common.breaker import BreakerPolicy
from connectors.common.exceptions import (
    InvalidConfigError,
    RateLimited,
    SourceCoolingDown,
    SourceDown,
)
from connectors.yahoo import bulk

SYMBOLS = [f"S{i}" for i in range(250)]
DAY = date(2026, 3, 5)


@pytest.fixture
def calls(monkeypatch):
    """Replace the download; `calls.fail` maps a call number to what it raises."""

    class Calls(list):
        fail: dict = {}

    calls = Calls()
    calls.fail = {}

    def fake(symbols, period):
        calls.append((symbols, period))
        if len(calls) in calls.fail:
            raise calls.fail[len(calls)]
        return {symbol: {DAY: 1.0} for symbol in symbols}

    monkeypatch.setattr(bulk, "_download_chunk", fake)
    monkeypatch.setattr(bulk, "_import_extra", lambda: None)  # yfinance need not be installed
    return calls


async def test_chunks_and_missing(calls):
    calls.fail = {2: ValueError("bad frame")}
    r = await bulk.download_closes(SYMBOLS, chunk_size=100)
    assert len(calls) == 3 and set(r.missing) == set(SYMBOLS[100:200])
    assert len(r.closes) == 150 and r.closes["S0"] == {DAY: 1.0}
    assert [len(chunk) for chunk, _ in calls] == [100, 100, 50]
    assert {period for _, period in calls} == {"1y"}


async def test_symbol_absent_from_a_chunk_is_missing(monkeypatch):
    monkeypatch.setattr(bulk, "_download_chunk", lambda symbols, period: {"A": {DAY: 2.0}})
    monkeypatch.setattr(bulk, "_import_extra", lambda: None)
    r = await bulk.download_closes(["A", "B", "A"], period="1mo")
    assert r.closes == {"A": {DAY: 2.0}} and r.missing == ["B"]


async def test_rate_limit_stops_run(calls):
    class YFRateLimitError(Exception):
        pass

    calls.fail = {1: YFRateLimitError("Too Many Requests")}
    with pytest.raises(RateLimited):
        await bulk.download_closes(SYMBOLS)
    assert len(calls) == 1


async def test_cooling_down_stops_run(calls):
    guard.configure(policy=BreakerPolicy(failure_threshold=1))
    calls.fail = {1: ConnectionError("reset")}  # opens the breaker

    with pytest.raises(SourceCoolingDown):
        await bulk.download_closes(SYMBOLS)

    assert len(calls) == 1


async def test_all_missing_is_source_down(calls):
    calls.fail = {1: ValueError(), 2: ConnectionError(), 3: ValueError()}
    with pytest.raises(SourceDown, match="no price data for any symbol"):
        await bulk.download_closes(SYMBOLS)
    assert len(calls) == 3


async def test_no_symbols_makes_no_call(calls):
    r = await bulk.download_closes([])
    assert (r.closes, r.missing, calls) == ({}, [], [])


async def test_chunk_size_must_be_positive(calls):
    with pytest.raises(InvalidConfigError):
        await bulk.download_closes(["A"], chunk_size=0)


async def test_missing_extra_is_a_config_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "yfinance", None)
    with pytest.raises(InvalidConfigError, match=r"install connectors\[yahoo-bulk\]"):
        await bulk.download_closes(["A"])


async def test_missing_extra_is_not_recorded_on_the_yahoo_breaker(monkeypatch):
    monkeypatch.setitem(sys.modules, "yfinance", None)
    with pytest.raises(InvalidConfigError):
        await bulk.download_closes(["A"])
    status = await guard.breaker_for("yahoo").status()
    assert status.last_failure_class is None and status.consecutive_failures == 0


def fake_yfinance(monkeypatch, frame):
    seen = []

    def download(symbols, **kwargs):
        seen.append((symbols, kwargs))
        return frame

    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(download=download))
    return seen


def test_frame_conversion(monkeypatch):
    pd = pytest.importorskip("pandas")
    nan = float("nan")
    index = pd.to_datetime(["2026-03-04", "2026-03-05"])
    columns = pd.MultiIndex.from_product([["AAA", "BBB"], ["Open", "Close"]])
    frame = pd.DataFrame([[1, 10.0, nan, nan], [2, nan, nan, nan]], index=index, columns=columns)
    seen = fake_yfinance(monkeypatch, frame)

    result = bulk._download_chunk(["aaa", "BBB", "CCC"], "1y")

    assert result == {"aaa": {date(2026, 3, 4): 10.0}}
    assert seen == [
        (
            ["aaa", "BBB", "CCC"],
            {
                "period": "1y",
                "interval": "1d",
                "group_by": "ticker",
                "progress": False,
                "threads": True,
                "auto_adjust": False,
            },
        )
    ]


def test_flat_frame_for_one_symbol(monkeypatch):
    pd = pytest.importorskip("pandas")
    frame = pd.DataFrame({"Close": [10.0]}, index=pd.to_datetime(["2026-03-05"]))
    fake_yfinance(monkeypatch, frame)
    assert bulk._download_chunk(["AAA"], "1y") == {"AAA": {DAY: 10.0}}
    assert bulk._download_chunk(["AAA", "BBB"], "1y") == {}
