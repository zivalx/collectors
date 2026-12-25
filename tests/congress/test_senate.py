"""Senate eFD: agreement flow, search paging and electronic PTR parsing (mocked; no network).

The Senate fixtures are constructed from the site's documented layout with fictional names (see
fixtures/congress/README.md); the live site refused automated requests from the development network.
"""

import json
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest

from connectors.common import guard
from connectors.common.breaker import BreakerPolicy
from connectors.common.exceptions import (
    BadData,
    Blocked,
    RateLimited,
    SourceCoolingDown,
    SourceDown,
)
from connectors.congress.common import ParsedReport
from connectors.congress.house import HouseClient
from connectors.congress.http import GENERIC_UA, congress_http, user_agent
from connectors.congress.senate import (
    AgreementError,
    SenateSession,
    parse_search_rows,
    parse_senate_ptr_html,
)
from tests.congress.support import make_http

FIXTURES = Path(__file__).parents[1] / "fixtures" / "congress"
HOME = "https://efdsearch.senate.gov/search/home/"


def _client(handler, **overrides):
    return make_http("senate", handler, **overrides)[0]


class FakeEfd:
    """Just enough of efdsearch: agreement gate, data endpoint, report pages."""

    def __init__(self, *, pages=None, expire_reports_once=False, landing=None):
        self.requests: list[httpx.Request] = []
        self.agreed = False
        self.pages = pages
        self.expire_reports_once = expire_reports_once
        self.landing = landing or (FIXTURES / "senate_landing.html").read_text()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path == "/search/home/" and request.method == "GET":
            return httpx.Response(200, text=self.landing, headers={"Set-Cookie": "csrftoken=COOKIETOKEN; Path=/"})
        if path == "/search/home/" and request.method == "POST":
            form = parse_qs(request.content.decode())
            if form.get("prohibition_agreement") == ["1"] and form.get("csrfmiddlewaretoken") == ["FORMTOKEN123abc"]:
                self.agreed = True
                return httpx.Response(302, headers={"Location": "/search/", "Set-Cookie": "sessionid=S1; Path=/"})
            return httpx.Response(200, text=self.landing)
        if path == "/search/":
            return httpx.Response(200, text="<html>search</html>")
        if not self.agreed:
            return httpx.Response(302, headers={"Location": "/search/home/"})
        if path == "/search/report/data/":
            form = parse_qs(request.content.decode())
            start = int(form["start"][0])
            if self.pages is not None:
                return httpx.Response(200, json=self.pages[start])
            return httpx.Response(200, json=json.loads((FIXTURES / "senate_search_page.json").read_text()))
        if path.startswith("/search/view/ptr/"):
            if self.expire_reports_once:
                self.expire_reports_once = False
                self.agreed = False
                return httpx.Response(302, headers={"Location": "/search/home/"})
            return httpx.Response(200, text=(FIXTURES / "senate_ptr_electronic.html").read_text())
        return httpx.Response(404)


async def test_agreement_flow_then_search():
    efd = FakeEfd()
    async with _client(efd) as client:
        session = SenateSession(client)
        refs = await session.search_ptrs(date(2026, 8, 28))

    get_home, post_home = efd.requests[0], efd.requests[1]
    assert get_home.method == "GET" and str(get_home.url) == HOME
    assert post_home.method == "POST" and str(post_home.url) == HOME
    assert parse_qs(post_home.content.decode()) == {
        "csrfmiddlewaretoken": ["FORMTOKEN123abc"], "prohibition_agreement": ["1"],
    }
    assert post_home.headers["Referer"] == HOME
    data_req = next(r for r in efd.requests if r.url.path == "/search/report/data/")
    form = parse_qs(data_req.content.decode(), keep_blank_values=True)
    assert form["report_types"] == ["[11]"] and form["start"] == ["0"] and form["length"] == ["100"]
    assert form["submitted_start_date"] == ["08/28/2026 00:00:00"]
    assert form["csrfmiddlewaretoken"] == ["COOKIETOKEN"]
    assert data_req.headers["Referer"] == "https://efdsearch.senate.gov/search/"
    assert data_req.headers["User-Agent"].startswith("connectors/0.2 (")

    assert [(r.report_id, r.kind, r.filed_on) for r in refs] == [
        ("1a2b3c4d-0000-4000-8000-000000000001", "electronic", date(2026, 11, 21)),
        ("ab12cd34-0000-4000-8000-000000000002", "paper", date(2026, 11, 19)),
        ("1a2b3c4d-0000-4000-8000-000000000003", "electronic", date(2026, 10, 3)),
    ]
    assert refs[0].member_name == "Jane Q Example"
    assert refs[0].url == "https://efdsearch.senate.gov/search/view/ptr/1a2b3c4d-0000-4000-8000-000000000001/"
    assert refs[1].url.endswith("/search/view/paper/AB12CD34-0000-4000-8000-000000000002/")


async def test_search_pages_until_total():
    row = lambda n: ["A", f"Member{n}", f"Member{n}, A (Senator)",  # noqa: E731
                     f'<a href="/search/view/ptr/{n:08d}-0000-4000-8000-000000000000/">PTR</a>', "11/02/2026"]
    pages = {
        0: {"recordsTotal": 150, "data": [row(i) for i in range(100)]},
        100: {"recordsTotal": 150, "data": [row(i) for i in range(100, 150)]},
    }
    efd = FakeEfd(pages=pages)
    async with _client(efd) as client:
        refs = await SenateSession(client).search_ptrs(date(2026, 11, 1))
    starts = [parse_qs(r.content.decode())["start"][0] for r in efd.requests if r.url.path == "/search/report/data/"]
    assert starts == ["0", "100"] and len(refs) == 150


async def test_missing_agreement_form_is_an_agreement_error():
    efd = FakeEfd(landing="<html>maintenance</html>")
    async with _client(efd) as client:
        with pytest.raises(AgreementError):
            await SenateSession(client).search_ptrs(date(2026, 11, 1))


async def test_blocked_site_raises_blocked_without_retrying():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(403, text="Access Denied")

    async with _client(handler) as client:
        with pytest.raises(Blocked):
            await SenateSession(client).search_ptrs(date(2026, 11, 1))
    assert len(calls) == 1  # a refusal is not retried


@pytest.mark.parametrize("status,error", [(429, RateLimited), (503, SourceDown)])
async def test_persistent_refusal_is_retried_twice_then_raised(status, error):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(status)

    http, _, sleep = make_http("senate", handler)
    async with http:
        with pytest.raises(error):
            await SenateSession(http).search_ptrs(date(2026, 11, 1))
    assert len(calls) == 3  # first try + two bounded retries, then give up
    assert sleep.calls == [4.0, 8.0]  # 5s and 10s, less the full jitter (rng 0)


async def test_expired_session_is_renewed_once_when_fetching_a_report():
    efd = FakeEfd(expire_reports_once=True)
    async with _client(efd) as client:
        session = SenateSession(client)
        refs = await session.search_ptrs(date(2026, 11, 1))
        html = await session.fetch_report(refs[0].url)
    assert "NVIDIA" in html
    posts = [r for r in efd.requests if r.url.path == "/search/home/" and r.method == "POST"]
    assert len(posts) == 2


def test_parse_search_rows_skips_malformed():
    data = {"recordsTotal": 3, "data": [
        ["A", "B", "B, A (Senator)", "no link here", "11/02/2026"],
        ["A", "B", "B, A (Senator)", '<a href="/search/view/annual/x/">Annual</a>', "11/02/2026"],
        ["A", "B"],
    ]}
    refs, total = parse_search_rows(data)
    assert refs == [] and total == 3


def test_parse_electronic_ptr():
    parsed = parse_senate_ptr_html((FIXTURES / "senate_ptr_electronic.html").read_text())
    assert parsed.readable and parsed.skipped_rows == 1  # row 5 has an impossible date
    nvda, msft, aapl, bill, spy = parsed.rows
    assert (nvda.row_index, nvda.owner, nvda.ticker, nvda.asset_type, nvda.transaction_type) == (
        0, "SP", "NVDA", "ST", "P",
    )
    assert nvda.transaction_date == date(2026, 11, 3) and nvda.notification_date is None
    assert (nvda.amount_low, nvda.amount_high, nvda.amount_text) == (15001, 50000, "$15,001 - $50,000")
    assert nvda.asset_name == "NVIDIA Corporation" and nvda.description is None
    assert (msft.owner, msft.transaction_type) == ("self", "S (partial)")
    assert (aapl.owner, aapl.asset_type, aapl.asset_name) == ("JT", "OP", "Apple Inc.")
    assert "Call" in aapl.description and "$200.00" in aapl.description
    assert (bill.owner, bill.ticker, bill.asset_type, bill.description) == ("DC", None, "GS", "Bought at auction")
    assert (spy.row_index, spy.asset_type, spy.transaction_type) == (5, "OT", "E")
    assert spy.asset_name == "SPDR S&P 500 ETF Trust" and (spy.amount_low, spy.amount_high) == (50_000_000, None)


def test_page_without_a_transactions_table_is_unreadable():
    assert parse_senate_ptr_html("<html><body><img src='scan.gif'></body></html>").readable is False


# --- guard wiring -----------------------------------------------------------------------------

AKAMAI = "<HTML><HEAD><TITLE>Access Denied</TITLE></HEAD><BODY>errors.edgesuite.net</BODY></HTML>"


async def test_senate_akamai_403_is_blocked_and_trips_breaker():
    http, seen, _ = make_http(
        "senate", lambda request: httpx.Response(403, html=AKAMAI), threshold=1
    )
    session = SenateSession(http)
    with pytest.raises(Blocked):
        await session.search_ptrs(date(2026, 11, 1))
    with pytest.raises(SourceCoolingDown):
        await session.search_ptrs(date(2026, 11, 1))
    assert len(seen) == 1


async def test_senate_agreement_error_is_blocked():
    assert issubclass(AgreementError, Blocked)


async def test_missing_agreement_form_is_counted_by_the_breaker():
    efd = FakeEfd(landing="<html>maintenance</html>")
    session = SenateSession(_client(efd, threshold=1))
    with pytest.raises(AgreementError):
        await session.accept_agreement()
    with pytest.raises(SourceCoolingDown):
        await session.accept_agreement()


async def test_rejected_agreement_is_counted_by_the_breaker():
    landing = (FIXTURES / "senate_landing.html").read_text().replace("FORMTOKEN123abc", "STALE")
    session = SenateSession(_client(FakeEfd(landing=landing), threshold=1))
    with pytest.raises(AgreementError):
        await session.accept_agreement()
    assert session.agreed is False
    with pytest.raises(SourceCoolingDown):
        await session.accept_agreement()


async def test_report_that_keeps_bouncing_is_an_agreement_error():
    efd = FakeEfd()

    def handler(request):
        if request.url.path.startswith("/search/view/ptr/"):
            efd.agreed = False
        return efd(request)

    session = SenateSession(_client(handler, threshold=1))
    url = "https://efdsearch.senate.gov/search/view/ptr/x/"
    with pytest.raises(AgreementError):
        await session.fetch_report(url)
    assert session.agreed is False
    with pytest.raises(SourceCoolingDown):
        await session.fetch_report(url)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="<html>oops</html>"),
        httpx.Response(200, json=[1]),
        httpx.Response(200, json={"error": "nope"}),
        # A layout change: rows arrive, but none has a PTR link and a date.
        httpx.Response(200, json={"recordsTotal": 1, "data": [["A", "B", "C", "PTR", "soon"]]}),
    ],
    ids=["not-json", "not-an-object", "no-rows", "no-parsable-rows"],
)
async def test_unusable_search_payload_is_bad_data_and_counted(response):
    efd = FakeEfd()

    def handler(request):
        if request.url.path == "/search/report/data/":
            return response
        return efd(request)

    session = SenateSession(_client(handler, threshold=1))
    with pytest.raises(BadData):
        await session.search_ptrs(date(2026, 11, 1))
    with pytest.raises(SourceCoolingDown):
        await session.search_ptrs(date(2026, 11, 1))


async def test_search_bounced_to_the_agreement_is_an_agreement_error():
    efd = FakeEfd()

    def handler(request):
        if request.url.path == "/search/report/data/":
            efd.agreed = False
        return efd(request)

    session = SenateSession(_client(handler))
    with pytest.raises(AgreementError):
        await session.search_ptrs(date(2026, 11, 1))
    assert session.agreed is False


async def test_fetch_ptr_electronic_and_paper():
    efd = FakeEfd()
    session = SenateSession(_client(efd))
    refs = await session.search_ptrs(date(2026, 8, 28))
    parsed = await session.fetch_ptr(refs[0])
    assert parsed.rows[0].ticker == "NVDA"
    before = len(efd.requests)
    assert await session.fetch_ptr(refs[1]) == ParsedReport(readable=False)
    assert len(efd.requests) == before


async def test_chambers_have_separate_breakers():
    """Built without doubles for the breaker, so the shared registry's are used."""
    guard.configure(policy=BreakerPolicy(failure_threshold=1))
    refusing = httpx.MockTransport(lambda r: httpx.Response(403))
    unchanged = httpx.MockTransport(lambda r: httpx.Response(304))
    senate = SenateSession(congress_http("senate", user_agent="t", transport=refusing))
    house = HouseClient(congress_http("house", user_agent="t", transport=unchanged))
    with pytest.raises(Blocked):
        await senate.accept_agreement()
    with pytest.raises(SourceCoolingDown):
        await senate.accept_agreement()
    assert (await house.fetch_index(2026, etag='"a"')).not_modified


def test_user_agent():
    assert user_agent("Jane jane@example.com") == "connectors/0.2 (Jane jane@example.com)"
    assert user_agent("x@example.com", app="other/1") == "other/1 (x@example.com)"
    assert user_agent("  ") == user_agent(None) == GENERIC_UA
    assert GENERIC_UA == "connectors/0.2 (congress disclosures reader)"


async def test_congress_http_settings():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200)

    http = congress_http("house", user_agent="app/1", transport=httpx.MockTransport(handler))
    async with http:
        await http.get("https://disclosures-clerk.house.gov/x")
    assert seen[0].headers["User-Agent"] == "app/1"
    assert seen[0].headers["Accept-Encoding"] == "gzip, deflate"


@pytest.mark.parametrize("asked,gap", [(50.0, 1.0), (0.5, 2.0)])
async def test_congress_http_paces_at_most_once_a_second(asked, gap):
    http, _, sleep = make_http("house", lambda r: httpx.Response(200), per_second=asked)
    async with http:
        await http.get("https://disclosures-clerk.house.gov/x")
        await http.get("https://disclosures-clerk.house.gov/x")
    assert sleep.calls == [pytest.approx(gap)]
