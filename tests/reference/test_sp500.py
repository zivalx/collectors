"""S&P 500 constituents from Wikipedia over MockTransport."""

import httpx
import pytest

from connectors.common.breaker import CircuitBreaker
from connectors.common.exceptions import BadData, Incomplete
from connectors.common.pacing import HostPacer
from connectors.common.status import InMemoryStatusStore
from connectors.sp500 import (
    MIN_CONSTITUENTS,
    Constituent,
    fetch_sp500_constituents,
    parse_constituents_html,
)
from connectors.sp500.client import _build_http
from tests.support import FakeClock, RecordingSleep, fixture_bytes, mock_transport


def small_html():
    return fixture_bytes("sp500/constituents_small.html").decode()


def table(count):
    rows = "".join(
        f"<tr><td>S{i}</td><td>Company {i}</td><td>Energy</td></tr>" for i in range(count)
    )
    return (
        '<table id="constituents"><tr><th>Symbol</th><th>Security</th>'
        f"<th>GICS Sector</th></tr>{rows}</table>"
    )


def http_for(html):
    """A SourceClient serving `html`, the requests it sent and its breaker."""
    clock = FakeClock()
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, html=html)

    breaker = CircuitBreaker("wikipedia", store=InMemoryStatusStore(), now=clock.now)
    http = _build_http(
        transport=mock_transport(handler),
        sleep=RecordingSleep(clock),
        rng=lambda: 0.0,
        clock_epoch=clock.epoch,
        pacer=HostPacer(clock=clock.monotonic),
        breaker=breaker,
    )
    return http, seen, breaker


def test_parse_constituents_converts_dots():
    rows = parse_constituents_html(small_html())
    assert [r.symbol for r in rows][-1] == "BRK-B" and rows[-1].wiki_symbol == "BRK.B"


def test_parse_reads_only_the_constituents_table():
    assert parse_constituents_html(small_html())[:2] == [
        Constituent(symbol="MMM", wiki_symbol="MMM", name="3M", sector="Industrials"),
        Constituent(
            symbol="T", wiki_symbol="T", name="AT&T", sector="Communication Services"
        ),
    ]
    assert len(parse_constituents_html(small_html())) == 3


def test_parse_copes_with_omitted_end_tags_nested_tables_and_no_sector():
    html = (
        '<table id="constituents"><tr><th>Symbol<th>Security<th>GICS Sector'
        "<tr><td>AAA<td>Alpha<table><tr><td>inner</td></tr></table><td>"
        "<tr><td>BBB<td>Beta<sup>[2]</table>"
        "<table><tr><td>CCC<td>Gamma</table>"
    )
    assert [(r.symbol, r.name, r.sector) for r in parse_constituents_html(html)] == [
        ("AAA", "Alpha", None),
        ("BBB", "Beta", None),
    ]


def test_parse_reads_columns_by_header_name():
    html = (
        '<table id="constituents"><tr><th>Security</th><th>GICS Sector<sup>[a]</sup></th>'
        "<th>Symbol</th></tr><tr><td>3M</td><td>Industrials</td><td>MMM</td></tr></table>"
    )
    assert [(r.symbol, r.name, r.sector) for r in parse_constituents_html(html)] == [
        ("MMM", "3M", "Industrials")
    ]


@pytest.mark.parametrize(
    "header",
    [
        "<th>Ticker</th><th>Security</th><th>GICS Sector</th>",
        "<th>Symbol</th><th>Company</th><th>GICS Sector</th>",
        "<th>Symbol</th><th>Security</th><th>Sector</th>",
        "",
    ],
    ids=["no-symbol", "no-security", "no-sector", "no-header"],
)
def test_parse_unknown_header_is_bad_data(header):
    html = (
        f'<table id="constituents"><tr>{header}</tr>'
        "<tr><td>MMM</td><td>3M</td><td>Industrials</td></tr></table>"
    )
    with pytest.raises(BadData, match="header"):
        parse_constituents_html(html)


async def test_changed_header_is_bad_data_on_the_breaker():
    html = table(503).replace("<th>Security</th>", "<th>Company</th>")
    http, seen, breaker = http_for(html)
    with pytest.raises(BadData):
        await fetch_sp500_constituents(http=http)
    assert len(seen) == 1 and (await breaker.status()).consecutive_failures == 1


async def test_too_few_constituents_is_incomplete():
    http, _, breaker = http_for(small_html())
    with pytest.raises(Incomplete) as ei:
        await fetch_sp500_constituents(http=http)
    assert ei.value.required == 450 == MIN_CONSTITUENTS
    assert ei.value.got == 3
    assert (await breaker.status()).state == "ok"


async def test_full_table_passes():
    http, seen, _ = http_for(table(503))
    rows = await fetch_sp500_constituents(http=http)
    assert len(rows) == 503
    assert str(seen[0].url) == (
        "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
    )
    assert seen[0].headers["User-Agent"] == (
        "connectors/0.2 (+https://github.com/zivalx/collectors)"
    )


async def test_user_agent_override():
    http, seen, _ = http_for(table(450))
    await fetch_sp500_constituents(http=http, user_agent="me/1.0")
    assert seen[0].headers["User-Agent"] == "me/1.0"


@pytest.mark.parametrize(
    "html",
    [
        "<html><body>maintenance</body></html>",
        '<table id="constituents"><tr><th>Symbol</th></tr></table>',
        "<![garbled",
    ],
)
async def test_page_without_the_table_is_bad_data_on_the_breaker(html):
    http, seen, breaker = http_for(html)
    for _ in range(20):
        with pytest.raises(Exception) as ei:
            await fetch_sp500_constituents(http=http)
        if len(seen) == 1:
            assert isinstance(ei.value, BadData)
    assert (await breaker.status()).state != "ok"


async def test_parser_failure_is_bad_data(monkeypatch):
    from connectors.sp500 import client as module

    def broken(html):
        raise AssertionError("bad markup")

    monkeypatch.setattr(module, "parse_constituents_html", broken)
    http, _, _ = http_for(table(450))
    with pytest.raises(BadData):
        await fetch_sp500_constituents(http=http)


async def test_caller_owned_client_is_left_open():
    http, _, _ = http_for(table(450))
    await fetch_sp500_constituents(http=http)
    assert not http._client.is_closed


async def test_own_client_is_closed(monkeypatch):
    from connectors.sp500 import client as module

    http, _, _ = http_for(table(450))
    monkeypatch.setattr(module, "_build_http", lambda: http)
    await fetch_sp500_constituents()
    assert http._client.is_closed
