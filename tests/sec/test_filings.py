"""recent_filings: edgartools behind the source guard. edgartools itself is never called."""

import sys
from datetime import date

import httpx
import pytest

from connectors.common import guard
from connectors.common.exceptions import BadData, InvalidConfigError, RateLimited, SourceDown
from connectors.sec import filings
from connectors.sec.filings import recent_filings
from connectors.sec.models import FilingSummary

IDENTITY = "Jane Doe jane@example.com"


def _fake(monkeypatch, result):
    calls = []

    def fetch(symbol, identity, limit):
        calls.append((symbol, identity, limit))
        if isinstance(result, BaseException):
            raise result
        return result

    monkeypatch.setitem(sys.modules, "edgar", type(sys)("edgar"))  # "installed"
    monkeypatch.setattr(filings, "_edgar_recent_filings", fetch)
    return calls


async def test_recent_filings_are_typed(monkeypatch):
    calls = _fake(
        monkeypatch,
        [
            {"form": "8-K", "filed": "2026-11-24", "description": "d", "accession_no": "a-1"},
            {"form": "4", "filed": None, "description": "", "accession_no": "a-2"},
        ],
    )
    found = await recent_filings("AAPL", identity=IDENTITY)
    assert calls == [("AAPL", IDENTITY, 20)]
    assert found == [
        FilingSummary(form="8-K", filed=date(2026, 11, 24), description="d", accession_no="a-1"),
        FilingSummary(form="4", filed=None, description="", accession_no="a-2"),
    ]


async def test_recent_filings_maps_errors(monkeypatch):
    _fake(monkeypatch, ConnectionError("boom"))
    with pytest.raises(SourceDown):
        await recent_filings("AAPL", identity=IDENTITY)
    [status] = await guard.source_statuses()
    assert status.source == "sec" and status.consecutive_failures == 1


async def test_recent_filings_403_is_rate_limited(monkeypatch):
    request = httpx.Request("GET", "https://data.sec.gov/submissions/x.json")
    response = httpx.Response(403, request=request)
    _fake(monkeypatch, httpx.HTTPStatusError("403", request=request, response=response))
    with pytest.raises(RateLimited):
        await recent_filings("AAPL", identity=IDENTITY)


async def test_recent_filings_bad_rows_are_bad_data(monkeypatch):
    _fake(monkeypatch, [{"filed": "2026-11-24"}])
    with pytest.raises(BadData):
        await recent_filings("AAPL", identity=IDENTITY)


async def test_recent_filings_requires_identity(monkeypatch):
    calls = _fake(monkeypatch, [])
    with pytest.raises(InvalidConfigError, match="SEC requests need an EDGAR identity"):
        await recent_filings("AAPL", identity="")
    assert calls == []


async def test_missing_edgartools_is_invalid_config(monkeypatch):
    monkeypatch.setitem(sys.modules, "edgar", None)  # makes `import edgar` fail
    with pytest.raises(InvalidConfigError, match=r"install connectors\[sec\]"):
        await recent_filings("AAPL", identity=IDENTITY)
    assert await guard.source_statuses() == []


async def test_missing_edgartools_is_not_hidden_by_a_cool_down(monkeypatch):
    _fake(monkeypatch, ConnectionError("boom"))
    for _ in range(5):
        with pytest.raises(SourceDown):
            await recent_filings("AAPL", identity=IDENTITY)
    before = await guard.source_statuses()
    monkeypatch.setitem(sys.modules, "edgar", None)
    with pytest.raises(InvalidConfigError):
        await recent_filings("AAPL", identity=IDENTITY)
    assert await guard.source_statuses() == before


class _Filing:
    form = "8-K"
    filing_date = date(2026, 11, 24)
    description = "Current report"
    accession_no = "a-1"


@pytest.mark.parametrize("latest", [[_Filing()], _Filing()], ids=["collection", "single"])
async def test_edgartools_usage(monkeypatch, latest):
    """`latest(n)` gives a collection, or a bare filing when there is only one."""
    used = []

    class Filings:
        def latest(self, n):
            used.append(n)
            return latest

    class Company:
        def __init__(self, symbol):
            used.append(symbol)

        def get_filings(self):
            return Filings()

    fake = type(sys)("edgar")
    fake.set_identity = used.append
    fake.Company = Company
    monkeypatch.setitem(sys.modules, "edgar", fake)

    [found] = await recent_filings("AAPL", identity=IDENTITY, limit=5)

    assert used == [IDENTITY, "AAPL", 5]
    assert found == FilingSummary(
        form="8-K", filed=date(2026, 11, 24), description="Current report", accession_no="a-1"
    )
