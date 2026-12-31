"""Yahoo connector: chart, quote, FX, search and screener over MockTransport."""

import asyncio
import copy
import logging
from datetime import date, datetime, timezone

import httpx
import pytest

from connectors.common import guard, source_statuses
from connectors.common.breaker import BreakerPolicy, CircuitBreaker
from connectors.common.exceptions import (
    BadData,
    Blocked,
    Incomplete,
    InvalidConfigError,
    NotFound,
    RateLimited,
    SourceCoolingDown,
    SourceDown,
)
from connectors.common.pacing import HostPacer
from connectors.common.source_client import RetryPolicy
from connectors.common.status import InMemoryStatusStore
from connectors.yahoo.client import (
    DEFAULT_USER_AGENT,
    YahooClient,
    YahooClientConfig,
    _build_http,
)
from connectors.yahoo.models import Split
from connectors.yahoo.units import (
    YIELD_SCALES,
    normalize_quote_currency,
    value_scale,
    yahoo_symbol,
)
from tests.support import FakeClock, RecordingSleep, fixture_json, mock_transport

CHART_PATH = "/v8/finance/chart/"


def make(handler):
    """A YahooClient on a fake clock and transport, with the requests it sent."""
    clock = FakeClock()
    seen = []

    def recording(request):
        seen.append(request)
        return handler(request)

    breaker = CircuitBreaker("yahoo", store=InMemoryStatusStore(), now=clock.now)
    # Only the test doubles: retries, pacing rate and headers are the connector's own.
    http = _build_http(
        YahooClientConfig(),
        transport=mock_transport(recording),
        sleep=RecordingSleep(clock),
        rng=lambda: 0.0,
        clock_epoch=clock.epoch,
        pacer=HostPacer(clock=clock.monotonic),
        breaker=breaker,
    )
    return YahooClient(http=http), seen, breaker


def chart(name):
    return fixture_json(f"yahoo/{name}.json")


def with_meta(name, **meta):
    """A chart fixture with meta keys replaced; a value of ... removes the key."""
    data = copy.deepcopy(chart(name))
    target = data["chart"]["result"][0]["meta"]
    for key, value in meta.items():
        if value is ...:
            target.pop(key, None)
        else:
            target[key] = value
    return data


def serve(body, status=200):
    return lambda request: httpx.Response(status, json=body)


def by_symbol(routes):
    def handler(request):
        symbol = request.url.path.removeprefix(CHART_PATH)
        status, body = routes[symbol]
        return httpx.Response(status, json=body)

    return handler


def epoch(*ymd):
    return int(datetime(*ymd, tzinfo=timezone.utc).timestamp())


async def test_chart_sends_period_with_start_and_range_otherwise():
    y, seen, _ = make(serve(chart("chart_us")))

    await y.get_chart("AAPL", start=date(2026, 12, 1))
    q = seen[-1].url.params
    assert "period1" in q and "range" not in q and q["events"] == "div,splits"
    assert int(q["period1"]) == epoch(2026, 12, 1) - 86400
    assert int(q["period2"]) > epoch(2026, 12, 1)
    assert q["interval"] == "1d"
    assert seen[-1].url.host == "query1.finance.yahoo.com"
    assert seen[-1].url.path == CHART_PATH + "AAPL"

    await y.get_chart("AAPL", start=date(2026, 12, 1), end=date(2026, 12, 5))
    assert int(seen[-1].url.params["period2"]) == epoch(2026, 12, 5) + 86400

    await y.get_chart("AAPL", range_="6mo")
    q = seen[-1].url.params
    assert q["range"] == "6mo" and "period1" not in q


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"start": date(2026, 1, 1), "range_": "1d"},
        {"range_": "1d", "end": date(2026, 1, 1)},
    ],
)
async def test_chart_needs_exactly_one_of_start_and_range(kwargs):
    y, seen, _ = make(serve(chart("chart_us")))
    with pytest.raises(InvalidConfigError):
        await y.get_chart("AAPL", **kwargs)
    assert seen == []


@pytest.mark.parametrize("status", [200, 400, 404, 422])
async def test_chart_error_body_is_not_found(status):
    y, seen, breaker = make(serve(chart("chart_error"), status))
    with pytest.raises(NotFound):
        await y.get_chart("ZZZZ", range_="1d")
    assert len(seen) == 1
    assert (await breaker.status()).consecutive_failures == 0


@pytest.mark.parametrize("status,error", [(400, BadData), (404, NotFound), (422, BadData)])
async def test_4xx_without_chart_error_keeps_its_class(status, error):
    y, _, _ = make(serve({"message": "nope"}, status))
    with pytest.raises(error):
        await y.get_chart("AAPL", range_="1d")


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, json={"chart": []}),
        httpx.Response(200, json=[]),
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"chart": {"result": [{"timestamp": 5}]}}),
    ],
)
async def test_unusable_chart_body_is_bad_data_seen_by_the_breaker(response):
    y, _, breaker = make(lambda request: response)
    with pytest.raises(BadData):
        await y.get_chart("AAPL", range_="1d")
    assert (await breaker.status()).consecutive_failures == 1


async def test_empty_result_is_not_found():
    y, _, _ = make(serve({"chart": {"result": [], "error": None}}))
    with pytest.raises(NotFound):
        await y.get_chart("AAPL", range_="1d")


async def test_server_errors_are_retried():
    y, seen, _ = make(serve({}, 500))
    with pytest.raises(SourceDown):
        await y.get_chart("AAPL", range_="1d")
    assert len(seen) == 3


async def test_retries_follow_the_connectors_policy():
    responses = iter([503, 503, 200])
    y, seen, _ = make(
        lambda request: httpx.Response(next(responses), json=chart("chart_us"))
    )

    assert (await y.get_quote("AAPL")).price == 103.5

    assert len(seen) == 3
    assert y._http._retry == RetryPolicy(max_attempts=3, base_delay=1.0)
    # base_delay 1.0, doubled, each at the bottom of its 20% jitter (rng gives 0).
    assert y._http._sleep.calls == pytest.approx([0.8, 1.6])


async def test_forbidden_is_blocked():
    y, _, _ = make(serve({}, 403))
    with pytest.raises(Blocked):
        await y.get_quote("AAPL")


async def test_ila_normalised_to_ils():
    y, _, _ = make(serve(chart("chart_ta")))
    q = await y.get_quote("LUMI.TA")
    assert (q.currency, q.unit_factor, q.price) == ("ILS", 0.01, 25.0)
    assert q.value_scale == 1.0
    assert q.exchange_tz == "Asia/Jerusalem"
    assert q.market_time == datetime.fromtimestamp(1772663400, timezone.utc)


@pytest.mark.parametrize(
    "code,expected",
    [
        ("ILA", ("ILS", 0.01)),
        ("GBp", ("GBP", 0.01)),
        ("GBX", ("GBP", 0.01)),
        ("ZAc", ("ZAR", 0.01)),
        ("zac", ("ZAR", 0.01)),
        ("GBP", ("GBP", 1.0)),
        ("", (None, 1.0)),
        (None, (None, 1.0)),
        ("usd", ("USD", 1.0)),
    ],
)
def test_normalize_quote_currency(code, expected):
    assert normalize_quote_currency(code) == expected


def test_value_scale():
    assert dict(YIELD_SCALES) == {"^TNX": 0.1, "^TYX": 0.1}
    assert value_scale("^tyx") == 0.1
    assert value_scale("AAPL") == 1.0


async def test_tnx_yield_scaled_by_tenth():
    y, seen, _ = make(serve(chart("chart_tnx")))
    q = await y.get_quote("^TNX")
    assert q.price == pytest.approx(4.25) and q.value_scale == 0.1
    assert q.previous_close == pytest.approx(4.2)
    assert q.change == pytest.approx(0.05)
    assert q.change_percent == pytest.approx(1.19, abs=0.01)
    assert q.exchange == "Cboe Indices"
    assert seen[0].url.path == CHART_PATH + "^TNX"
    assert seen[0].url.params["range"] == "1d"

    bar = (await y.get_chart("^TNX", range_="1d")).bars[0]
    assert (bar.open, bar.close, bar.volume) == (4.21, 4.25, 0)


async def test_minor_unit_change_is_scaled_and_percent_is_raw():
    body = with_meta("chart_ta", previousClose=2000)
    y, _, _ = make(serve(body))
    q = await y.get_quote("LUMI.TA")
    assert (q.previous_close, q.change, q.change_percent) == (20.0, 5.0, 25.0)


@pytest.mark.parametrize("previous", [..., None, 0])
async def test_change_is_none_without_a_usable_previous_close(previous):
    y, _, _ = make(serve(with_meta("chart_tnx", chartPreviousClose=previous)))
    q = await y.get_quote("^TNX")
    assert (q.previous_close, q.change, q.change_percent) == (None, None, None)


async def test_quote_falls_back_to_last_bar_close():
    y, _, _ = make(serve(with_meta("chart_us", regularMarketPrice=...)))
    q = await y.get_quote("AAPL")
    assert q.price == 103.0


@pytest.mark.parametrize(
    "body",
    [
        chart("chart_empty"),
        with_meta("chart_us", regularMarketPrice=0),
        with_meta("chart_us", regularMarketPrice=-1),
    ],
    ids=["empty", "zero", "negative"],
)
async def test_quote_without_price_is_bad_data_never_zero(body):
    y, _, breaker = make(serve(body))
    with pytest.raises(BadData):
        await y.get_quote("X")
    assert (await breaker.status()).consecutive_failures == 0


async def test_price_less_symbols_do_not_cool_yahoo_down():
    no_price = with_meta("chart_us", regularMarketPrice=0)
    routes = {f"N{i}": (200, no_price) for i in range(7)}
    y, _, breaker = make(by_symbol({**routes, "AAPL": (200, chart("chart_us"))}))

    for symbol in routes:
        with pytest.raises(BadData):
            await y.get_quote(symbol)

    assert (await y.get_quote("AAPL")).price == 103.5
    status = await breaker.status()
    assert (status.consecutive_failures, status.cooldown_until) == (0, None)
    assert status.last_failure_class is None


async def test_quote_from_a_chart_with_only_metadata():
    y, _, _ = make(serve(chart("chart_meta_only")))

    q = await y.get_quote("AAPL")

    assert (q.price, q.currency) == (77.25, "USD")
    assert (q.previous_close, q.change, q.change_percent) == (None, None, None)
    assert q.market_time == datetime.fromtimestamp(1772557200, timezone.utc)
    assert (await y.get_chart("AAPL", range_="1d")).bars == []


async def test_get_quotes_reports_failures_and_never_zero():
    no_price = with_meta("chart_empty", regularMarketPrice=None)
    y, _, _ = make(
        by_symbol(
            {
                "AAPL": (200, chart("chart_us")),
                "ZZZZ": (200, chart("chart_error")),
                "NOP": (200, no_price),
            }
        )
    )
    b = await y.get_quotes(["AAPL", "ZZZZ", "NOP"])
    assert list(b.quotes) == ["AAPL"] and b.failures == {"ZZZZ": "NotFound", "NOP": "BadData"}


async def test_get_quotes_is_capped_at_max_concurrency(monkeypatch):
    y = YahooClient(YahooClientConfig(max_concurrency=2))
    running, peak = 0, 0

    async def fake_quote(symbol):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0)
        running -= 1
        raise NotFound(symbol)

    monkeypatch.setattr(y, "get_quote", fake_quote)
    batch = await y.get_quotes(["A", "B", "C", "D", "E"])
    assert peak == 2 and len(batch.failures) == 5
    await y.aclose()


async def test_get_quotes_does_not_swallow_bugs(monkeypatch):
    y, _, _ = make(serve(chart("chart_us")))

    async def broken(symbol):
        raise ZeroDivisionError

    monkeypatch.setattr(y, "get_quote", broken)
    with pytest.raises(ZeroDivisionError):
        await y.get_quotes(["A"])


async def test_bars_in_exchange_timezone_and_split_adjclose():
    y, _, _ = make(
        by_symbol(
            {
                "TEVA.TA": (200, chart("chart_ta")),
                "AAPL": (200, chart("chart_split_div")),
                "MSFT": (200, chart("chart_us")),
            }
        )
    )

    ta = await y.get_chart("TEVA.TA", start=date(2026, 3, 1))
    assert ta.meta.exchange_tz == "Asia/Jerusalem"
    assert (ta.meta.currency, ta.meta.unit_factor) == ("ILS", 0.01)
    assert ta.meta.regular_market_price == 25.0
    bar = ta.bars[0]
    assert bar.date == date(2026, 3, 5)  # 22:30 UTC on the 4th
    assert (bar.open, bar.high, bar.low, bar.close, bar.adjclose) == (24.0, 25.5, 23.9, 25.0, 25.0)
    assert bar.volume == 12345

    split = await y.get_chart("AAPL", start=date(2026, 3, 1))
    assert [b.close for b in split.bars] == [50.0, 50.0, 50.0]
    assert split.bars[0].adjclose == 48.5
    assert split.bars[-1].adjclose == split.bars[-1].close

    us = await y.get_chart("MSFT", start=date(2026, 3, 1))
    assert [b.close for b in us.bars] == [100.5, 103.0]  # the null close is dropped
    assert us.symbol == "MSFT"


async def test_unknown_timezone_dates_in_utc():
    y, _, _ = make(serve(with_meta("chart_ta", exchangeTimezoneName="Nowhere/City")))
    result = await y.get_chart("X", range_="1d")
    assert result.meta.exchange_tz == "UTC"
    assert result.bars[0].date == date(2026, 3, 4)


async def test_fx_rate_and_history():
    history = with_meta("chart_us", currency="ILS")
    history["chart"]["result"][0]["indicators"]["quote"][0]["close"] = [3.6, 0, 3.7]
    y, seen, _ = make(by_symbol({"ILS=X": (200, history)}))

    assert await y.get_fx_rate("usd") == 1.0
    assert seen == []
    assert await y.get_fx_rate("ils") == 103.5
    assert seen[-1].url.path == CHART_PATH + "ILS=X"

    points = await y.get_fx_history("ILS", date(2026, 3, 1), date(2026, 3, 6))
    assert [(p.date, p.rate) for p in points] == [(date(2026, 3, 3), 3.6), (date(2026, 3, 5), 3.7)]
    assert int(seen[-1].url.params["period2"]) == epoch(2026, 3, 6) + 86400


@pytest.mark.parametrize("price", [..., None, 0])
async def test_fx_rate_without_price_is_bad_data(price):
    # A last close is there, but only regularMarketPrice counts for a live rate.
    y, _, breaker = make(serve(with_meta("chart_us", regularMarketPrice=price)))
    with pytest.raises(BadData):
        await y.get_fx_rate("ILS")
    assert (await breaker.status()).consecutive_failures == 0


async def test_fx_history_keeps_only_the_days_asked_for():
    # Bars on 3, 4 and 5 March; Yahoo is asked from a day early.
    body = with_meta("chart_split_div", currency="ILS")
    y, _, _ = make(serve(body))

    points = await y.get_fx_history("ILS", date(2026, 3, 4), date(2026, 3, 4))
    assert [p.date for p in points] == [date(2026, 3, 4)]

    with pytest.raises(Incomplete):
        await y.get_fx_history("ILS", date(2026, 3, 6), date(2026, 3, 9))


async def test_empty_fx_history_is_incomplete():
    y, _, _ = make(serve(chart("chart_empty")))
    with pytest.raises(Incomplete):
        await y.get_fx_history("ILS", date(2026, 3, 1), date(2026, 3, 6))


async def test_search_and_screener_shapes():
    def handler(request):
        name = "search" if request.url.path == "/v1/finance/search" else "screener"
        return httpx.Response(200, json=chart(name))

    y, seen, _ = make(handler)

    hits = await y.search("teva", limit=5)
    assert [h.symbol for h in hits] == ["TEVA", "TEVA.TA"]
    assert hits[0].long_name == "Teva Pharmaceutical Industries Limited"
    assert (hits[0].exchange, hits[0].exchange_name, hits[0].quote_type) == ("NYQ", "NYSE", "EQUITY")
    assert hits[0].currency is None and hits[1].currency == "ILA"
    q = seen[-1].url.params
    assert (q["q"], q["quotesCount"], q["newsCount"], q["listsCount"]) == ("teva", "5", "0", "0")
    assert seen[-1].url.host == "query2.finance.yahoo.com"

    rows = await y.screener("day_gainers", count=2)
    assert [(r.symbol, r.short_name, r.change_percent) for r in rows] == [
        ("AAA", "Alpha Corp", 12.5),
        ("BBB", None, 8.25),
    ]
    assert seen[-1].url.path == "/v1/finance/screener/predefined/saved"
    q = seen[-1].url.params
    assert (q["scrIds"], q["count"], q["formatted"]) == ("day_gainers", "2", "false")


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"finance": {"result": None}},
        {"finance": {"result": []}},
        {"finance": {"result": [{}]}},
        {"finance": {"result": [{"quotes": None}]}},
    ],
)
async def test_screener_without_quotes_is_bad_data(body):
    y, _, breaker = make(serve(body))
    with pytest.raises(BadData):
        await y.screener("day_gainers")
    assert (await guard.breaker_for("yahoo_screener").status()).consecutive_failures == 1
    assert (await breaker.status()).consecutive_failures == 0


async def test_search_without_quotes_is_bad_data():
    y, _, _ = make(serve({"news": []}))
    with pytest.raises(BadData):
        await y.search("teva")


def test_yahoo_symbol_crypto():
    assert yahoo_symbol("btc", "crypto") == "BTC-USD" and yahoo_symbol("BTC-USD", "crypto") == "BTC-USD"
    assert yahoo_symbol("aapl", "stock") == "AAPL"


async def test_default_http_sends_the_user_agent():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={})

    config = YahooClientConfig()
    assert (config.requests_per_second, config.timeout, config.max_concurrency) == (2.0, 10, 4)
    async with _build_http(config, transport=mock_transport(handler)) as http:
        assert http.source == "yahoo"
        await http.get("https://query1.finance.yahoo.com/x")
    assert seen[0].headers["user-agent"] == config.user_agent
    assert config.user_agent.startswith("Mozilla/5.0")


async def test_closes_only_the_http_it_built():
    async with YahooClient() as owned:
        pass
    assert owned._http._client.is_closed

    injected, _, _ = make(serve(chart("chart_us")))
    async with injected:
        pass
    assert not injected._http._client.is_closed


def test_default_user_agent_is_the_short_one():
    # Yahoo answers a full Chrome string with 429 on the screener and v7 quote.
    assert DEFAULT_USER_AGENT == "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"
    assert YahooClientConfig().user_agent == DEFAULT_USER_AGENT


@pytest.mark.parametrize(
    "source,path,call",
    [
        ("yahoo_screener", "/screener/", lambda y: y.screener("day_gainers")),
        ("yahoo_search", "/search", lambda y: y.search("apple")),
    ],
)
async def test_refusals_off_the_chart_do_not_cool_chart_calls(source, path, call):
    def handler(request):
        if path in request.url.path:
            return httpx.Response(429)
        return httpx.Response(200, json=chart("chart_us"))

    y, seen, chart_breaker = make(handler)
    guard.configure(policy=BreakerPolicy(failure_threshold=1))

    with pytest.raises(RateLimited) as refused:
        await call(y)
    assert refused.value.source == source
    with pytest.raises(SourceCoolingDown) as cooling:
        await call(y)
    assert cooling.value.source == source

    sent = len(seen)
    assert (await y.get_quote("AAPL")).price > 0
    assert len(seen) == sent + 1
    assert (await chart_breaker.status()).consecutive_failures == 0
    states = {s.source: s.consecutive_failures for s in await source_statuses()}
    assert states[source] >= 1 and states.get("yahoo", 0) == 0


@pytest.mark.parametrize(
    "source,call",
    [
        ("yahoo_screener", lambda y: y.screener("day_gainers")),
        ("yahoo_search", lambda y: y.search("apple")),
    ],
)
async def test_bad_payload_off_the_chart_carries_its_source(source, call):
    y, _, _ = make(serve({}))
    with pytest.raises(BadData) as error:
        await call(y)
    assert error.value.source == source


# --- splits ---


def with_splits(*events):
    data = copy.deepcopy(chart("chart_split_div"))
    data["chart"]["result"][0]["events"] = {
        "splits": {str(i): event for i, event in enumerate(events)}
    }
    return data


def split(stamp, numerator, denominator):
    return {"date": stamp, "numerator": numerator, "denominator": denominator}


@pytest.mark.parametrize("numerator, denominator, ratio", [(4, 1, 4.0), (1, 8, 0.125)])
async def test_chart_reports_splits(numerator, denominator, ratio):
    event = split(epoch(2026, 3, 4, 14, 30), numerator, denominator)
    y, _, _ = make(serve(with_splits(event)))
    found = await y.get_chart("AAPL", start=date(2026, 3, 1))
    assert found.splits == (Split(day=date(2026, 3, 4), ratio=ratio),)


async def test_split_day_is_in_the_exchanges_zone_and_splits_are_in_order():
    data = with_splits(split(epoch(2026, 3, 5, 2), 2, 1), split(epoch(2025, 1, 6, 15), 3, 2))
    y, _, _ = make(serve(data))
    found = await y.get_chart("AAPL", start=date(2025, 1, 1))
    assert [(s.day, s.ratio) for s in found.splits] == [
        (date(2025, 1, 6), 1.5),
        (date(2026, 3, 4), 2.0),
    ]


async def test_chart_without_events_has_no_splits():
    y, _, _ = make(serve(chart("chart_split_div")))
    assert (await y.get_chart("AAPL", start=date(2026, 3, 1))).splits == ()


@pytest.mark.parametrize(
    "bad",
    [
        "4:1",
        {"numerator": 4, "denominator": 1},
        split(1772634600, 4, 0),
        split(1772634600, 0, 1),
        split(1772634600, -4, 1),
        split(1772634600, "x", 1),
        split(10**20, 4, 1),
    ],
)
async def test_malformed_split_is_skipped(bad):
    y, _, _ = make(serve(with_splits(bad, split(epoch(2026, 3, 4, 14, 30), 4, 1))))
    found = await y.get_chart("AAPL", start=date(2026, 3, 1))
    assert [s.ratio for s in found.splits] == [4.0]
    assert len(found.bars) == 3


@pytest.mark.parametrize("events", [[], "none", {"splits": []}, {"dividends": {}}])
async def test_odd_events_block_leaves_the_chart_usable(events):
    data = copy.deepcopy(chart("chart_split_div"))
    data["chart"]["result"][0]["events"] = events
    y, _, _ = make(serve(data))
    found = await y.get_chart("AAPL", start=date(2026, 3, 1))
    assert found.splits == () and len(found.bars) == 3


def skipped_split_lines(caplog):
    return [r.getMessage() for r in caplog.records if "source_skipped_splits" in r.getMessage()]


async def test_skipped_splits_are_counted_in_one_log_line(caplog):
    data = with_splits(
        "secret-payload",
        split(1772634600, 4, 0),
        split(epoch(2026, 3, 4, 14, 30), 4, 1),
    )
    y, _, _ = make(serve(data))
    with caplog.at_level(logging.INFO):
        await y.get_chart("AAPL", start=date(2026, 3, 1))
    assert skipped_split_lines(caplog) == ["source_skipped_splits source=yahoo count=2"]
    assert "secret-payload" not in caplog.text


async def test_readable_splits_log_nothing(caplog):
    y, _, _ = make(serve(with_splits(split(epoch(2026, 3, 4, 14, 30), 4, 1))))
    with caplog.at_level(logging.INFO):
        await y.get_chart("AAPL", start=date(2026, 3, 1))
    assert skipped_split_lines(caplog) == []
