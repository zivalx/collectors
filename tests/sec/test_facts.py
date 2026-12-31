"""SecClient company figures and submissions: parsing, errors and the `sec_data` source."""

import json
import logging
import threading
from datetime import date, datetime, timezone
from decimal import Decimal

import httpx
import pytest

from connectors.common import source_statuses
from connectors.common.exceptions import (
    BadData,
    Incomplete,
    InvalidConfigError,
    NotFound,
    RateLimited,
)
from connectors.sec import CompanyRecord, Fact, FilingRow
from connectors.sec import client as sec_client
from tests.sec.test_sec_client import make, ok, tickers_payload
from tests.support import fixture_bytes, fixture_json

CIK = 1234567
FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK0001234567.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK0001234567.json"
OLDER_URL = "https://data.sec.gov/submissions/CIK0001234567-submissions-001.json"


def body(name):
    content = fixture_bytes(f"sec/{name}.json")
    return lambda request: httpx.Response(200, content=content)


def submissions(request):
    name = "submissions_older_small" if "-submissions-" in request.url.path else "submissions_small"
    return body(name)(request)


def row(**changes):
    base = {
        "end": "2025-09-27",
        "val": 1,
        "accn": "0001234567-25-000079",
        "form": "10-K",
        "filed": "2025-10-31",
    }
    return {k: v for k, v in {**base, **changes}.items() if v is not ...}


def facts_payload(rows):
    return {"facts": {"us-gaap": {"Assets": {"units": {"USD": rows}}}}}


def skipped_lines(caplog):
    return [r.getMessage() for r in caplog.records if "source_skipped_rows" in r.getMessage()]


async def statuses():
    return {s.source: s for s in await source_statuses()}


# --- company facts ---


async def test_company_facts_url_has_the_ten_digit_number():
    sec, seen, _ = make(body("companyfacts_small"))
    await sec.get_company_facts(CIK)
    assert [str(r.url) for r in seen] == [FACTS_URL]


async def test_company_facts_and_submissions_need_an_identity():
    sec, seen, _ = make(ok({}), identity=None)
    with pytest.raises(InvalidConfigError, match="EDGAR identity"):
        await sec.get_company_facts(CIK)
    with pytest.raises(InvalidConfigError, match="EDGAR identity"):
        await sec.get_submissions(CIK)
    assert seen == []


async def test_company_facts_are_read_exactly_as_sent():
    sec, _, _ = make(body("companyfacts_small"))
    facts = await sec.get_company_facts(CIK)

    assert len(facts) == 5
    first, again = [f for f in facts if f.tag == "EarningsPerShareDiluted"]
    assert first == Fact(
        taxonomy="us-gaap",
        tag="EarningsPerShareDiluted",
        unit="USD/shares",
        start=date(2023, 10, 1),
        end=date(2024, 9, 28),
        value=Decimal("6.10"),
        accession_no="0001234567-24-000081",
        form="10-K",
        filed=date(2024, 11, 1),
    )
    assert str(first.value) == "6.10"  # not through a float
    assert str(again.value) == "-0.07" and again.filed == date(2025, 10, 31)
    shares = next(f for f in facts if f.taxonomy == "dei")
    assert isinstance(shares.value, Decimal) and shares.value == 15_000_000_000


async def test_balance_sheet_item_has_no_start():
    sec, _, _ = make(body("companyfacts_small"))
    assets = [f for f in await sec.get_company_facts(CIK) if f.tag == "Assets"]
    assert [f.start for f in assets] == [None, None]


async def test_tags_filter_by_name_in_every_taxonomy():
    sec, _, _ = make(body("companyfacts_small"))
    facts = await sec.get_company_facts(CIK, {"Assets", "NotThere"})
    assert [(f.taxonomy, f.tag, f.unit) for f in facts] == [
        ("us-gaap", "Assets", "USD"),
        ("ifrs-full", "Assets", "EUR"),
    ]
    assert await sec.get_company_facts(CIK, set()) == []


async def test_missing_company_is_not_found():
    sec, seen, _ = make(lambda r: httpx.Response(404))
    with pytest.raises(NotFound) as caught:
        await sec.get_company_facts(CIK)
    assert caught.value.source == "sec_data" and len(seen) == 1


async def test_403_is_rate_limited():
    sec, seen, _ = make(lambda r: httpx.Response(403))
    with pytest.raises(RateLimited) as caught:
        await sec.get_company_facts(CIK)
    assert caught.value.source == "sec_data" and len(seen) == 3


@pytest.mark.parametrize(
    "content",
    [
        b"{}",
        b"[1]",
        b"not json",
        b'{"facts": []}',
        b'{"facts": {"us-gaap": {"Assets": {}}}}',
        b'{"facts": {"us-gaap": {"Assets": {"units": {"USD": {}}}}}}',
    ],
)
async def test_company_facts_bad_shape_is_bad_data(content):
    sec, seen, _ = make(lambda r: httpx.Response(200, content=content))
    with pytest.raises(BadData) as caught:
        await sec.get_company_facts(CIK)
    assert caught.value.source == "sec_data" and len(seen) == 1


@pytest.mark.parametrize(
    "bad",
    [
        "not a row",
        row(val=...),
        row(val=None),
        row(val="12"),
        row(val=True),
        row(val=float("nan")),
        row(end="2025-13-01"),
        row(start="soon"),
        row(accn=""),
        row(form=10),
        row(filed=...),
    ],
)
async def test_one_malformed_fact_is_skipped_and_logged_once(bad, caplog):
    content = json.dumps(facts_payload([row()] * 199 + [bad])).encode()
    sec, _, _ = make(lambda r: httpx.Response(200, content=content))
    with caplog.at_level(logging.INFO):
        assert len(await sec.get_company_facts(CIK)) == 199
    assert skipped_lines(caplog) == ["source_skipped_rows source=sec_data count=1"]


@pytest.mark.parametrize("good, bad", [(7, 3), (1, 3), (396, 4)])
async def test_three_rows_or_one_percent_malformed_is_tolerated(good, bad):
    sec, _, _ = make(ok(facts_payload([row()] * good + [row(val=None)] * bad)))
    assert len(await sec.get_company_facts(CIK)) == good


@pytest.mark.parametrize("bad", [1, 3])
async def test_no_readable_row_is_bad_data_and_not_an_empty_company(bad):
    sec, _, _ = make(ok(facts_payload([row(val=None)] * bad)))
    with pytest.raises(BadData):
        await sec.get_company_facts(CIK)


@pytest.mark.parametrize("good, bad", [(6, 4), (395, 5)])
async def test_over_three_and_over_one_percent_malformed_is_bad_data(good, bad):
    sec, _, _ = make(ok(facts_payload([row()] * good + [row(val=None)] * bad)))
    with pytest.raises(BadData, match=f"{bad} of {good + bad}"):
        await sec.get_company_facts(CIK)


@pytest.mark.parametrize("tags", ["Assets", b"Assets"])
async def test_tags_as_one_string_is_a_type_error(tags):
    sec, seen, _ = make(body("companyfacts_small"))
    with pytest.raises(TypeError, match="tags"):
        await sec.get_company_facts(CIK, tags)
    assert seen == []


async def test_tags_may_be_any_iterable_of_names():
    sec, _, _ = make(body("companyfacts_small"))
    assert len(await sec.get_company_facts(CIK, (t for t in ["Assets"]))) == 2


# --- submissions ---


async def test_submissions_company_and_recent_filings():
    sec, seen, _ = make(submissions)
    record = await sec.get_submissions(CIK)

    assert [str(r.url) for r in seen] == [SUBMISSIONS_URL]
    assert record == CompanyRecord(
        cik=CIK,
        name="Example Widgets Inc.",
        sic="3571",
        sic_description="Electronic Computers",
        fiscal_year_end="0925",
        entity_type="operating",
        tickers=("EXWI", "EXWIP"),
        filings=(
            FilingRow(
                accession_no="0001234567-25-000079",
                form="10-K",
                filed=date(2025, 10, 31),
                accepted_at=datetime(2025, 10, 31, 6, 1, 26, tzinfo=timezone.utc),
                period_end=date(2025, 9, 27),
            ),
            FilingRow(
                accession_no="0001234567-25-000070",
                form="8-K",
                filed=date(2025, 9, 2),
                accepted_at=None,
                period_end=None,
            ),
        ),
    )


async def test_older_reads_and_appends_each_older_page():
    data = fixture_json("sec/submissions_small.json")
    data["filings"]["files"].append({"name": "CIK0001234567-submissions-002.json"})

    def handler(request):
        if request.url.path == "/submissions/CIK0001234567.json":
            return httpx.Response(200, json=data)
        return body("submissions_older_small")(request)

    sec, seen, _ = make(handler)
    record = await sec.get_submissions(CIK, older=True)

    assert [str(r.url) for r in seen] == [
        SUBMISSIONS_URL,
        OLDER_URL,
        OLDER_URL.replace("-001", "-002"),
    ]
    assert [f.form for f in record.filings] == ["10-K", "8-K", "10-Q", "10-Q"]
    assert record.filings[-1].filed == date(2015, 5, 1)


async def test_empty_company_fields_are_none():
    data = fixture_json("sec/submissions_small.json")
    data.update(sic="", sicDescription="", fiscalYearEnd=None, entityType="", tickers=[])
    del data["filings"]["files"]
    sec, _, _ = make(ok(data))
    record = await sec.get_submissions(CIK, older=True)
    assert (record.sic, record.sic_description, record.fiscal_year_end) == (None, None, None)
    assert record.entity_type is None and record.tickers == ()


@pytest.mark.parametrize("column", ["form", "primaryDocument"])
async def test_columns_of_unequal_length_are_bad_data(column):
    data = fixture_json("sec/submissions_small.json")
    data["filings"]["recent"][column].pop()
    sec, _, _ = make(ok(data))
    with pytest.raises(BadData):
        await sec.get_submissions(CIK)


@pytest.mark.parametrize(
    "change",
    [
        {"name": None},
        {"cik": "x"},
        {"filings": {}},
        {"filings": {"recent": {}}},
        {"sic": 3571},
        {"tickers": "EXWI"},
    ],
)
async def test_submissions_bad_shape_is_bad_data(change):
    data = {**fixture_json("sec/submissions_small.json"), **change}
    sec, _, _ = make(ok(data))
    with pytest.raises(BadData):
        await sec.get_submissions(CIK)


@pytest.mark.parametrize("name", ["../secret.json", "https://example.com/x.json", 7])
async def test_older_page_with_a_strange_name_is_bad_data(name):
    data = fixture_json("sec/submissions_small.json")
    data["filings"]["files"] = [{"name": name}]
    sec, seen, _ = make(ok(data))
    with pytest.raises(BadData):
        await sec.get_submissions(CIK, older=True)
    assert len(seen) == 1


@pytest.mark.parametrize("files", [[{"name": "../secret.json"}], [{}], "odd"])
async def test_older_page_names_are_not_read_without_older(files):
    data = fixture_json("sec/submissions_small.json")
    data["filings"]["files"] = files
    sec, _, _ = make(ok(data))
    assert len((await sec.get_submissions(CIK)).filings) == 2


async def test_missing_older_page_is_incomplete_not_not_found():
    def handler(request):
        if "-submissions-" in request.url.path:
            return httpx.Response(404)
        return submissions(request)

    sec, seen, _ = make(handler)
    with pytest.raises(Incomplete) as caught:
        await sec.get_submissions(CIK, older=True)
    assert not isinstance(caught.value, NotFound)
    assert caught.value.source == "sec_data" and len(seen) == 2
    assert (caught.value.got, caught.value.required) == (0, 1)


async def test_missing_company_submissions_stay_not_found():
    sec, _, _ = make(lambda r: httpx.Response(404))
    with pytest.raises(NotFound):
        await sec.get_submissions(CIK, older=True)


async def test_one_malformed_filing_is_skipped_and_logged_once(caplog):
    columns = {
        "accessionNumber": ["a"] * 200,
        "form": ["8-K"] * 200,
        "filingDate": ["2025-01-02"] * 199 + ["never"],
        "reportDate": [""] * 200,
        "acceptanceDateTime": [""] * 200,
    }
    data = fixture_json("sec/submissions_small.json")
    data["filings"]["recent"] = columns
    sec, _, _ = make(ok(data))
    with caplog.at_level(logging.INFO):
        assert len((await sec.get_submissions(CIK)).filings) == 199
    assert skipped_lines(caplog) == ["source_skipped_rows source=sec_data count=1"]

    columns["form"] = [""] * 3 + ["8-K"] * 197  # and one bad date: 4
    sec, _, _ = make(ok(data))
    with pytest.raises(BadData, match="4 of 200"):
        await sec.get_submissions(CIK)


# --- the source guard ---


async def test_data_calls_have_their_own_source_and_share_the_pace():
    def handler(request):
        if request.url.host == "data.sec.gov":
            return body("companyfacts_small")(request)
        return httpx.Response(200, json=tickers_payload(1000))

    sec, _, sleep = make(handler, requests_per_second=4.0)
    await sec.get_company_tickers()
    await sec.get_company_facts(CIK)
    assert sleep.calls == [pytest.approx(0.25)]
    assert "sec_data" in await statuses()


async def test_bad_data_counts_against_sec_data_only():
    sec, _, _ = make(ok({}))
    with pytest.raises(BadData):
        await sec.get_company_facts(CIK)
    found = await statuses()
    assert found["sec_data"].consecutive_failures == 1
    assert "sec" not in found or found["sec"].consecutive_failures == 0


async def test_parsing_runs_off_the_event_loop(monkeypatch):
    threads = []
    real = sec_client.parse_company_facts

    def parse(content, tags):
        threads.append(threading.current_thread())
        return real(content, tags)

    monkeypatch.setattr(sec_client, "parse_company_facts", parse)
    sec, _, _ = make(body("companyfacts_small"))
    await sec.get_company_facts(CIK)
    assert threads and threads[0] is not threading.main_thread()
