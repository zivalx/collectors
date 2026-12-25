"""House PTR parsing on real Clerk filings (see fixtures/congress/README.md), plus HouseClient."""

import io
import sys
import zipfile
from datetime import date
from pathlib import Path

import httpx
import pytest

from connectors.common.exceptions import (
    BadData,
    InvalidConfigError,
    NotFound,
    SourceCoolingDown,
)
from connectors.congress.common import ParsedReport, parse_amount
from connectors.congress.house import (
    HouseClient,
    HouseIndex,
    PtrParseError,
    index_url,
    index_years,
    parse_house_index,
    parse_house_ptr_pdf,
    parse_house_ptr_text,
    pdf_url,
    read_index_zip,
)
from tests.congress.support import make_http

FIXTURES = Path(__file__).parents[1] / "fixtures" / "congress"


def _text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


# --- amounts ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text,low,high",
    [
        ("$1,001 - $15,000", 1001, 15000),
        ("$15,001 -\n$50,000", 15001, 50000),
        ("$1,000,001 - $5,000,000", 1_000_001, 5_000_000),
        ("Over $50,000,000", 50_000_000, None),
        ("Spouse/DC Over $1,000,000", 1_000_000, None),
        ("$1,001", 1001, 1001),
        ("--", None, None),
        ("", None, None),
    ],
)
def test_parse_amount(text, low, high):
    assert parse_amount(text) == (low, high)


# --- index ------------------------------------------------------------------------------------


def test_index_keeps_only_periodic_transaction_reports():
    refs = parse_house_index((FIXTURES / "house_index_2026FD_excerpt.xml").read_bytes())
    by_id = {r.doc_id: r for r in refs}
    assert set(by_id) == {"20036849", "20035811", "20036875", "20036844", "9116361", "20033751"}
    hern = by_id["20036875"]
    assert hern.member_name == "Kevin Hern" and hern.state == "OK" and hern.district == "01"
    assert hern.filed_on == date(2026, 11, 24) and hern.year == 2026
    assert hern.pdf_url == "https://disclosures-clerk.house.gov/public_disc/ptr-pdfs/2026/20036875.pdf"
    assert by_id["20036844"].member_name == "Thomas H. Kean Jr"


def test_index_skips_malformed_members():
    xml = b"""<?xml version="1.0"?><FinancialDisclosure>
      <Member><Last>X</Last><First>Y</First><FilingType>P</FilingType><StateDst>CA01</StateDst>
        <Year>2026</Year><FilingDate>not a date</FilingDate><DocID>20000001</DocID></Member>
      <Member><Last>X</Last><First>Y</First><FilingType>P</FilingType><StateDst>CA01</StateDst>
        <Year>2026</Year><FilingDate>2/3/2026</FilingDate><DocID></DocID></Member>
      <Member><Last>Ok</Last><First>Fine</First><FilingType>P</FilingType><StateDst></StateDst>
        <Year>2026</Year><FilingDate>2/3/2026</FilingDate><DocID>20000003</DocID></Member>
    </FinancialDisclosure>"""
    refs = parse_house_index(xml)
    assert [r.doc_id for r in refs] == ["20000003"]
    assert refs[0].state is None and refs[0].district is None


def test_index_rejects_garbage():
    with pytest.raises(PtrParseError):
        parse_house_index(b"<html>not the index")


# --- PTR PDFs ---------------------------------------------------------------------------------


def test_two_page_pdf_with_purchases_and_wrapped_lines():
    parsed = parse_house_ptr_pdf((FIXTURES / "house_ptr_20035811.pdf").read_bytes())
    assert parsed.readable and parsed.skipped_rows == 0
    rows = parsed.rows
    assert [(r.owner, r.ticker, r.transaction_type) for r in rows] == [
        ("self", "ADSK", "S"), ("SP", "ADSK", "S"),
        ("SP", "IBKR", "P"), ("self", "IBKR", "P"),
        ("SP", "NFLX", "S"), ("self", "NFLX", "S"),
        ("SP", "ZTS", "S"), ("self", "ZTS", "S"),  # page 2
    ]
    assert [r.row_index for r in rows] == list(range(8))
    ibkr = rows[2]
    assert ibkr.asset_name == "Interactive Brokers Group, Inc. - Class A Common Stock"
    assert ibkr.asset_type == "ST"
    assert ibkr.transaction_date == date(2026, 10, 2) and ibkr.notification_date == date(2026, 11, 1)
    assert (ibkr.amount_low, ibkr.amount_high) == (1001, 15000)
    assert rows[4].asset_name == "Netflix, Inc. - Common Stock"  # "(NFLX)\n[ST]" wrapped


def test_scanned_paper_pdf_is_unreadable_not_an_error():
    parsed = parse_house_ptr_pdf((FIXTURES / "house_ptr_paper_9116361.pdf").read_bytes())
    assert parsed.readable is False and parsed.rows == []


def test_broken_pdf_raises_parse_error():
    with pytest.raises(PtrParseError):
        parse_house_ptr_pdf(b"%PDF-1.7 truncated")


def test_row_split_across_pages_bonds_and_descriptions():
    parsed = parse_house_ptr_text(_text("house_ptr_20036844.txt"))
    rows = parsed.rows
    assert [r.ticker for r in rows] == ["JNJ", "MSFT", "SYK", None, "WBD", "WBD"]
    msft = rows[1]
    assert msft.transaction_type == "S (partial)" and (msft.amount_low, msft.amount_high) == (15001, 50000)
    bond = rows[3]
    assert bond.asset_name == "U.S. Treasury Note" and bond.asset_type == "GS"
    assert bond.transaction_type == "P" and bond.transaction_date == date(2026, 10, 20)
    assert (bond.amount_low, bond.amount_high) == (50001, 100000)
    assert bond.description == "3.875%, 06/15/2028"
    last = rows[5]  # its "F S / S O / D" lines are on the next page
    assert last.owner == "SP" and last.transaction_date == date(2026, 10, 7)
    assert last.description.startswith("Non-discretionary transaction")
    # the "Investment Vehicle Details" section after the table is not read as a row description
    assert rows[4].description.startswith("Non-discretionary transaction")


def test_joint_owner_bond_dates_inside_asset_name_and_three_pages():
    rows = parse_house_ptr_text(_text("house_ptr_20036875.txt")).rows
    assert len(rows) == 12
    assert all(r.owner in ("JT", "self") for r in rows)
    muni = next(r for r in rows if r.transaction_type == "P")
    assert muni.asset_name == "MARSHALL CNTY OKLA EDL FACS AUTH EDL 05.00000% 09/01/2031"
    assert muni.ticker is None and muni.asset_type == "GS"
    psx = next(r for r in rows if r.ticker == "PSX")  # asset and anchor on one line
    assert psx.owner == "JT" and psx.asset_name == "Phillips 66 Common Stock"
    stx = rows[-1]
    assert stx.owner == "self" and stx.ticker == "STX"
    royal = next(r for r in rows if r.asset_type == "CS")
    assert royal.description == "Royal Bank of Canada Note"
    # "D: Family Revocable Trust" belongs to the vehicle list, not the last row
    assert stx.description is None


HEADER = (
    "T\x00\x00\x00\nID Owner Asset Transaction\nType\nDate Notification\nDate\nAmount Cap.\n"
    "Gains >\n$200?\n"
)
FOOTER = "* For the complete list of asset type abbreviations, please visit https://fd.house.gov/x.\n"


def test_synthetic_options_over_amount_missing_ticker_and_bad_date():
    text = (
        HEADER
        + "SP Apple Inc. - Common Stock (AAPL)\n[OP]\nP 01/05/2026 01/20/2026 Over $50,000,000\n"
        + "F\x00\x00 S\x00\x00: New\n"
        + "D\x00\x00\x00: Purchased 10 call options, strike $200, expiring\n"
        + "DC Some Private Fund LP [OT]\nP 02/01/2026 02/10/2026 $15,001 - $50,000\n"
        + "Bogus Corp (BOG) [ST]\nS 13/45/2026 02/10/2026 $1,001 - $15,000\n"
        + "Berkshire Hathaway Inc. New (BRK.B) [ST] E 03/01/2026 03/02/2026 $1,001 - $15,000\n"
        + FOOTER
    )
    parsed = parse_house_ptr_text(text)
    assert parsed.skipped_rows == 1  # month 13
    opt, fund, brk = parsed.rows
    assert (opt.owner, opt.ticker, opt.asset_type) == ("SP", "AAPL", "OP")
    assert (opt.amount_low, opt.amount_high) == (50_000_000, None)
    assert opt.description == "Purchased 10 call options, strike $200, expiring"
    assert (fund.owner, fund.ticker, fund.asset_name) == ("DC", None, "Some Private Fund LP")
    assert (brk.ticker, brk.transaction_type, brk.row_index) == ("BRK.B", "E", 3)


def test_text_without_a_transactions_table_is_unreadable():
    assert parse_house_ptr_text("").readable is False
    assert parse_house_ptr_text("Clerk of the House\nsomething else\n").readable is False


# --- HouseClient ------------------------------------------------------------------------------

PDF_URL = pdf_url(2026, "20035811")


def index_zip(name: str = "2026FD.xml") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr(name, (FIXTURES / "house_index_2026FD_excerpt.xml").read_bytes())
    return buffer.getvalue()


def make(handler, **overrides):
    http, seen, sleep = make_http("house", handler, **overrides)
    return HouseClient(http), seen, sleep


async def test_house_index_200_returns_refs_and_validators():
    def handler(request):
        return httpx.Response(
            200,
            content=index_zip(),
            headers={"ETag": '"v2"', "Last-Modified": "Tue, 24 Nov 2026 10:00:00 GMT"},
        )

    house, seen, _ = make(handler)
    idx = await house.fetch_index(2026)
    assert str(seen[0].url) == index_url(2026)
    assert "If-None-Match" not in seen[0].headers and "If-Modified-Since" not in seen[0].headers
    assert idx.refs == read_index_zip(index_zip(), 2026) and len(idx.refs) == 6
    assert (idx.etag, idx.last_modified) == ('"v2"', "Tue, 24 Nov 2026 10:00:00 GMT")
    assert idx.not_modified is False


async def test_house_index_304_not_modified():
    house, seen, _ = make(lambda request: httpx.Response(304))
    idx = await house.fetch_index(2026, etag='"abc"')
    assert idx.not_modified and seen[0].headers["If-None-Match"] == '"abc"'
    assert idx == HouseIndex(refs=[], etag='"abc"', last_modified=None, not_modified=True)


async def test_house_index_sends_if_modified_since():
    house, seen, _ = make(lambda request: httpx.Response(304))
    stamp = "Tue, 24 Nov 2026 10:00:00 GMT"
    idx = await house.fetch_index(2026, last_modified=stamp)
    assert seen[0].headers["If-Modified-Since"] == stamp and idx.last_modified == stamp


async def test_house_index_404_not_found():
    house, seen, _ = make(lambda request: httpx.Response(404), threshold=1)
    for _ in range(2):  # a missing year does not cool the source down
        with pytest.raises(NotFound):
            await house.fetch_index(2027)
    assert len(seen) == 2


@pytest.mark.parametrize(
    "body",
    [b"<html>maintenance</html>", index_zip("other.xml"), index_zip()[:200]],
    ids=["not-a-zip", "no-xml", "truncated"],
)
async def test_house_index_unreadable_zip_is_bad_data_and_counted(body):
    house, seen, _ = make(lambda request: httpx.Response(200, content=body), threshold=1)
    with pytest.raises(BadData):
        await house.fetch_index(2026)
    with pytest.raises(SourceCoolingDown):
        await house.fetch_index(2026)
    assert len(seen) == 1


@pytest.mark.parametrize(
    "body, reason",
    [(b"<html>maintenance</html>", "not a zip"), (index_zip("other.xml"), "has no XML")],
)
async def test_house_index_error_keeps_its_reason(body, reason):
    house, _, _ = make(lambda request: httpx.Response(200, content=body))
    with pytest.raises(PtrParseError, match=reason) as caught:
        await house.fetch_index(2026)
    assert caught.value.source == "congress_house"


async def test_house_index_corrupt_member_is_bad_data():
    body = bytearray(index_zip())
    body[60] ^= 0xFF  # inside the stored member: the CRC check fails
    house, _, _ = make(lambda request: httpx.Response(200, content=bytes(body)))
    with pytest.raises(BadData):
        await house.fetch_index(2026)


async def test_fetch_ptr_parses_the_pdf():
    body = (FIXTURES / "house_ptr_20035811.pdf").read_bytes()
    house, seen, _ = make(lambda request: httpx.Response(200, content=body))
    parsed = await house.fetch_ptr(PDF_URL)
    assert str(seen[0].url) == PDF_URL and len(parsed.rows) == 8


async def test_paper_pdf_unreadable():
    body = (FIXTURES / "house_ptr_paper_9116361.pdf").read_bytes()
    house, _, _ = make(lambda request: httpx.Response(200, content=body))
    assert (await house.fetch_ptr(PDF_URL)).readable is False


async def test_broken_pdf_is_unreadable_and_not_counted():
    house, seen, _ = make(
        lambda request: httpx.Response(200, content=b"%PDF-1.7 truncated"), threshold=1
    )
    for _ in range(2):
        assert await house.fetch_ptr(PDF_URL) == ParsedReport(readable=False)
    assert len(seen) == 2


@pytest.mark.parametrize(
    "body",
    [b"<html><title>Please wait</title></html>", b""],
    ids=["html-interstitial", "empty"],
)
async def test_ptr_body_that_is_not_a_pdf_is_bad_data_and_counted(body):
    house, seen, _ = make(lambda request: httpx.Response(200, content=body), threshold=1)
    with pytest.raises(BadData, match="not a PDF"):
        await house.fetch_ptr(PDF_URL)
    with pytest.raises(SourceCoolingDown):
        await house.fetch_ptr(PDF_URL)
    assert len(seen) == 1


async def test_missing_pypdf_is_a_config_error_before_any_request(monkeypatch):
    monkeypatch.setitem(sys.modules, "pypdf", None)
    house, seen, _ = make(lambda request: httpx.Response(200, content=b""), threshold=1)
    with pytest.raises(InvalidConfigError, match=r"install connectors\[congress\]"):
        await house.fetch_ptr(PDF_URL)
    with pytest.raises(InvalidConfigError, match=r"install connectors\[congress\]"):
        parse_house_ptr_pdf(b"%PDF-1.7")
    assert seen == []


def test_index_years_cover_the_backfill_window():
    assert index_years(date(2026, 1, 10), 30) == [2025, 2026]
