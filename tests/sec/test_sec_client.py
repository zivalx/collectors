"""SecClient: identity header, fair-access pacing, retries, ticker list, EFTS and Archives."""

from datetime import date

import httpx
import pytest

from connectors.common.breaker import CircuitBreaker
from connectors.common.exceptions import (
    BadData,
    Incomplete,
    InvalidConfigError,
    NotFound,
    RateLimited,
)
from connectors.common.pacing import HostPacer
from connectors.common.status import InMemoryStatusStore
from connectors.sec.client import (
    ARCHIVES,
    EFTS_URL,
    GENERIC_UA,
    SecClient,
    SecClientConfig,
    _build_http,
)
from connectors.sec.models import CompanyTicker, Form4Ref
from tests.support import FakeClock, RecordingSleep, fixture_bytes, fixture_json, mock_transport

IDENTITY = "Jane Doe jane@example.com"
DAY = date(2026, 11, 24)


def make(handler, *, identity=IDENTITY, **config_kw):
    """A SecClient built by the connector's own `_build_http`, with test doubles."""
    config = SecClientConfig(identity=identity, **config_kw)
    clock = FakeClock()
    sleep = RecordingSleep(clock)
    seen: list[httpx.Request] = []

    def recording(request):
        seen.append(request)
        return handler(request)

    http = _build_http(
        config,
        transport=mock_transport(recording),
        sleep=sleep,
        rng=lambda: 0.0,
        clock_epoch=clock.epoch,
        pacer=HostPacer(clock=clock.monotonic),
        breaker=CircuitBreaker("sec", store=InMemoryStatusStore(), now=clock.now),
    )
    return SecClient(config, http=http), seen, sleep


def tickers_payload(count):
    return {
        str(i): {"cik_str": i + 1, "ticker": f"t{i}", "title": f"Company {i}"} for i in range(count)
    }


def ok(payload):
    return lambda request: httpx.Response(200, json=payload)


def efts(hits, total):
    return {"hits": {"total": {"value": total}, "hits": hits}}


def _hit(n: int, form: str = "4") -> dict:
    acc = f"0000000000-26-{n:06d}"
    return {
        "_id": f"{acc}:form4.xml",
        "_source": {
            "adsh": acc,
            "form": form,
            "file_date": "2026-11-24",
            "ciks": ["0000000001", "0000000002"],
        },
    }


def _ref() -> Form4Ref:
    return Form4Ref(
        accession_no="0001213900-26-123678",
        form="4",
        filed_on=DAY,
        xml_name="ownership.xml",
        ciks=("0001730172",),
    )


# --- identity, pacing, retries ---


async def test_user_agent_is_identity():
    sec, seen, _ = make(ok(tickers_payload(1000)))
    await sec.get_company_tickers()
    assert seen[0].headers["User-Agent"] == "Jane Doe jane@example.com"


async def test_every_request_carries_the_identity_user_agent():
    def handler(request):
        if request.url.host == "efts.sec.gov":
            return httpx.Response(200, json=efts([], 0))
        return httpx.Response(200, content=b"<ownershipDocument/>")

    sec, seen, _ = make(handler)
    await sec.search_filings(["4"], DAY, DAY)
    await sec.fetch_form4_xml(_ref())
    assert [r.headers["User-Agent"] for r in seen] == [IDENTITY] * 2


@pytest.mark.parametrize("identity", [None, "", "   "])
async def test_tickers_without_identity_use_generic_ua(identity):
    sec, seen, _ = make(ok(tickers_payload(1000)), identity=identity)
    assert len(await sec.get_company_tickers()) == 1000
    assert seen[0].headers["User-Agent"] == GENERIC_UA == "connectors/0.2 (SEC reader)"


async def test_efts_requires_identity():
    sec, seen, _ = make(ok(efts([], 0)), identity=None)
    with pytest.raises(InvalidConfigError, match="SEC requests need an EDGAR identity"):
        await sec.search_filings(["4"], DAY, DAY)
    with pytest.raises(InvalidConfigError):
        await sec.search_form4_filings(DAY, DAY)
    with pytest.raises(InvalidConfigError):
        await sec.fetch_form4_xml(_ref())
    assert seen == []


@pytest.mark.parametrize(
    "identity",
    [
        "Jane Doe\njane@example.com",
        "Jane Doe\r\njane@example.com",
        "Jane\tDoe jane@example.com",
        "Jane Doe\x00 jane@example.com",
    ],
)
def test_identity_with_control_characters_is_rejected_at_build(identity):
    with pytest.raises(InvalidConfigError, match="control characters") as caught:
        SecClient(SecClientConfig(identity=identity))
    assert "Jane" not in str(caught.value) and "example.com" not in str(caught.value)


@pytest.mark.parametrize("identity", [None, "", " \n ", "Jane Doe jane@example.com\n"])
async def test_missing_identity_or_outer_newline_still_builds(identity):
    async with SecClient(SecClientConfig(identity=identity)):
        pass


def test_rate_above_ten_rejected():
    with pytest.raises(InvalidConfigError):
        SecClient(SecClientConfig(identity="x", requests_per_second=11))


async def test_rate_of_ten_is_allowed_and_own_client_is_closed():
    async with SecClient(SecClientConfig(identity="x", requests_per_second=10)) as sec:
        pass
    assert sec._http._client.is_closed


async def test_throttle_spaces_requests_under_the_fair_access_limit():
    sec, _, sleep = make(ok(tickers_payload(1000)), requests_per_second=4.0)
    for _ in range(3):
        await sec.get_company_tickers()
    assert sleep.calls == [pytest.approx(0.25), pytest.approx(0.25)]


async def test_429_backs_off_with_retry_after_then_succeeds():
    responses = [
        httpx.Response(429, headers={"Retry-After": "7"}),
        httpx.Response(200, json=tickers_payload(1000)),
    ]
    sec, seen, sleep = make(lambda r: responses.pop(0))
    assert len(await sec.get_company_tickers()) == 1000
    assert len(seen) == 2
    assert max(sleep.calls) >= 7


async def test_403_is_rate_limited_and_retried():
    responses = [
        httpx.Response(403),
        httpx.Response(403),
        httpx.Response(200, json=tickers_payload(1000)),
    ]
    sec, seen, sleep = make(lambda r: responses.pop(0))
    await sec.get_company_tickers()
    assert len(seen) == 3
    assert sleep.calls == [pytest.approx(4.0), pytest.approx(8.0)]  # base 5 s, jitter at its low end


async def test_persistent_403_raises_rate_limited_after_bounded_retries():
    sec, seen, _ = make(lambda r: httpx.Response(403))
    with pytest.raises(RateLimited):
        await sec.get_company_tickers()
    assert len(seen) == 3  # first try + two retries, then stop


async def test_404_is_not_retried():
    sec, seen, _ = make(lambda r: httpx.Response(404))
    with pytest.raises(NotFound):
        await sec.fetch_form4_xml(_ref())
    assert len(seen) == 1


# --- company tickers ---


async def test_tickers_are_typed_and_upper_cased():
    payload = {**tickers_payload(997), **{
        f"x{k}": v for k, v in fixture_json("sec/company_tickers_small.json").items()
    }}
    sec, seen, _ = make(ok(payload))
    tickers = await sec.get_company_tickers()
    assert str(seen[0].url) == "https://www.sec.gov/files/company_tickers.json"
    assert tickers[-1] == CompanyTicker(cik=1067983, ticker="BRK-B", title="BERKSHIRE HATHAWAY INC")


async def test_ticker_list_too_small_is_incomplete():
    sec, _, _ = make(ok(fixture_json("sec/company_tickers_small.json")))
    with pytest.raises(Incomplete) as caught:
        await sec.get_company_tickers()
    assert (caught.value.got, caught.value.required) == (3, 1000)


@pytest.mark.parametrize("payload", [[1, 2], {"0": {"ticker": "A", "title": "no cik"}}])
async def test_ticker_list_bad_shape_is_bad_data(payload):
    sec, _, _ = make(ok(payload))
    with pytest.raises(BadData):
        await sec.get_company_tickers()


# --- EFTS ---


async def test_form4_refs_from_efts_fixture():
    sec, seen, _ = make(ok(fixture_json("sec/efts_form4_search.json")))
    refs = await sec.search_form4_filings(date(2026, 11, 23), date(2026, 11, 24))

    assert len(seen) == 1
    assert str(seen[0].url).startswith(EFTS_URL + "?")
    params = seen[0].url.params
    assert params["forms"] == "4" and params["startdt"] == "2026-11-23"
    assert params["enddt"] == "2026-11-24" and params["dateRange"] == "custom"
    assert "from" not in params and "q" not in params
    assert seen[0].headers["User-Agent"] == IDENTITY
    by_acc = {r.accession_no: r for r in refs}
    assert set(by_acc) == {
        "0001193125-26-475251",
        "0001018724-26-000058",
        "0000905148-26-005172",
        "0001213900-26-123678",
    }
    mnr = by_acc["0001213900-26-123678"]
    assert mnr.form == "4" and mnr.filed_on == date(2026, 11, 24)
    assert mnr.xml_name == "ownership.xml"
    assert mnr.xml_url == f"{ARCHIVES}/1730172/000121390026123678/ownership.xml"
    assert mnr.xml_url == (
        "https://www.sec.gov/Archives/edgar/data/1730172/000121390026123678/ownership.xml"
    )
    assert by_acc["0001193125-26-475251"].form == "4/A"


async def test_search_pages_until_total_and_dedupes():
    pages = {
        "0": efts([_hit(i) for i in range(100)], 150),
        "100": efts([_hit(i) for i in range(95, 150)], 150),
    }
    sec, seen, _ = make(lambda r: httpx.Response(200, json=pages[r.url.params.get("from", "0")]))
    refs = await sec.search_form4_filings(DAY, DAY)

    assert [r.url.params.get("from", "0") for r in seen] == ["0", "100"]
    assert len(refs) == 150 and len({r.accession_no for r in refs}) == 150


async def test_search_skips_malformed_hits():
    bad = efts(
        [
            {"_id": "no-colon", "_source": {}},
            {"_id": "0000000000-26-000001:primary.htm", "_source": {"form": "4", "ciks": ["1"]}},
            {"_id": "0000000000-26-000002:form4.xml", "_source": {"form": "4", "ciks": ["abc"]}},
            {"_id": "0000000000-26-000003:form4.xml", "_source": {"form": "5", "ciks": ["1"]}},
            "not a hit",
            {"_id": "0000000000-26-000004:form4.xml", "_source": "nope"},
            _hit(7),
        ],
        7,
    )
    sec, _, _ = make(ok(bad))
    refs = await sec.search_form4_filings(DAY, DAY)
    assert [r.accession_no for r in refs] == ["0000000000-26-000007"]


async def test_search_filings_returns_hits_and_sends_forms_and_query():
    hit = {
        "_id": "0000000000-26-000001:primary.htm",
        "_source": {"form": "8-K", "file_date": "bad", "ciks": ["1"], "tickers": ["aapl"]},
    }
    sec, seen, _ = make(ok(efts([hit], 1)))
    result = await sec.search_filings(["8-K", "4"], DAY, DAY, query='"merger"')

    assert seen[0].url.params["forms"] == "8-K,4"
    assert seen[0].url.params["q"] == '"merger"'
    assert (result.total, result.truncated) == (1, False)
    [found] = result.hits
    assert found.accession_no == "0000000000-26-000001" and found.file_name == "primary.htm"
    assert found.form == "8-K" and found.file_date is None
    assert found.ciks == ("1",) and found.tickers == ("AAPL",)
    assert found.raw == hit


async def test_search_stops_at_the_page_cap_and_says_so():
    sec, seen, _ = make(
        lambda r: httpx.Response(
            200, json=efts([_hit(int(r.url.params.get("from", "0")) + i) for i in range(100)], 500)
        )
    )
    result = await sec.search_filings(["4"], DAY, DAY, max_pages=2)
    assert len(seen) == 2
    assert (len(result.hits), result.total, result.truncated) == (200, 500, True)


@pytest.mark.parametrize(
    "payload",
    [{}, {"hits": {"hits": []}}, {"hits": {"total": {"value": "x"}, "hits": []}}, efts({}, 0)],
)
async def test_search_bad_shape_is_bad_data(payload):
    sec, seen, _ = make(ok(payload))
    with pytest.raises(BadData):
        await sec.search_filings(["4"], DAY, DAY)
    assert len(seen) == 1


# --- Archives ---


async def test_fetch_form4_xml_returns_the_bytes():
    body = fixture_bytes("sec/form4_buy_director_multi_owner.xml")
    sec, seen, _ = make(lambda r: httpx.Response(200, content=body))
    assert await sec.fetch_form4_xml(_ref()) == body
    assert str(seen[0].url) == f"{ARCHIVES}/1730172/000121390026123678/ownership.xml"


@pytest.mark.parametrize("body", [b"", b"  <!DOCTYPE html><html></html>", b"<HTML></HTML>"])
async def test_fetch_form4_xml_rejects_a_page_that_is_not_xml(body):
    sec, _, _ = make(lambda r: httpx.Response(200, content=body))
    with pytest.raises(BadData):
        await sec.fetch_form4_xml(_ref())


# --- one rate for all SEC hosts ---


def _www_and_efts(request):
    if request.url.host == "efts.sec.gov":
        return httpx.Response(200, json=efts([], 0))
    if request.url.path.endswith(".xml"):
        return httpx.Response(200, content=b"<ownershipDocument/>")
    return httpx.Response(200, json=tickers_payload(1000))


async def test_www_and_efts_are_paced_together():
    sec, seen, sleep = make(_www_and_efts, requests_per_second=4.0)
    await sec.get_company_tickers()
    await sec.search_filings(["4"], DAY, DAY)
    await sec.fetch_form4_xml(_ref())
    await sec.search_filings(["4"], DAY, DAY)
    assert [r.url.host for r in seen] == ["www.sec.gov", "efts.sec.gov"] * 2
    assert sleep.calls == [pytest.approx(0.25)] * 3


async def test_403_on_efts_pauses_www_too():
    def handler(request):
        if request.url.host == "efts.sec.gov":
            return httpx.Response(403)
        return _www_and_efts(request)

    sec, _, sleep = make(handler)
    with pytest.raises(RateLimited):
        await sec.search_filings(["4"], DAY, DAY)
    del sleep.calls[:]
    await sec.get_company_tickers()
    assert sleep.calls == [pytest.approx(16.0)]  # the pause left by the last efts 403
