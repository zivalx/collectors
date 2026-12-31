# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [0.3.0] - 2026-12-31

### Added

- `SecClient.get_company_facts(cik, tags=None)`: the company's figures from SEC
  `companyfacts` as `Fact` records, values as `Decimal`.
- `SecClient.get_submissions(cik, older=False)`: SIC code, year end, tickers and
  filing list as a `CompanyRecord`; `older=True` also reads the older pages.
- Both report to the source `sec_data`, with its own breaker and the SEC pace.
  Apps' health pages will show the new name.
- Yahoo: `Chart.splits`, a tuple of `Split(day, ratio)`, filled when the chart is
  read with `start=`.
- `SourceClient.get_parsed_in_thread(url, parse)`: like `get_parsed`, with the
  body bytes parsed in a worker thread.

## [0.2.1] - 2026-12-26

### Fixed

- Yahoo: the default User-Agent is now
  `Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)`. Verified on 2026-12-25 from
  inside a container, Yahoo answered the full Chrome string with HTTP 429 on the
  screener and v7 quote (200 on chart), and the short string with 200 on chart
  and screener.
- Yahoo: screener or search refusals no longer cool down chart, daily bar, quote
  and FX calls.

### Changed

- `YahooClient.screener` reports to the source `yahoo_screener` and
  `YahooClient.search` to `yahoo_search`, each with its own breaker; their errors
  carry that `source`. Apps' health pages will show both names. Everything else
  stays on `yahoo`.

### Added

- `SourceClient.with_source(source)`: the same client under another source name.

## [0.2.0] - 2026-12-24

### Added

- Source guard (`connectors.common`, exported from `connectors`):
  - Errors `SourceError`, `RateLimited`, `Blocked`, `SourceDown`, `NotFound`,
    `AuthFailed`, `BadData`, `Incomplete`, `SourceCoolingDown`. They subclass the
    existing exception classes.
  - `SourceClient` and `RetryPolicy`: per-host pacing, jittered retries,
    `Retry-After` support, challenge-page detection, secret redaction. Includes
    `validate=` / `validate_json=` checks that run inside the retry loop and
    breaker, `get_parsed(url, parse)`, `pace_key=` (several hosts share one rate
    and pause; SEC uses it), `add_secret()` and `pause()`.
  - `CircuitBreaker` and `BreakerPolicy`; `StatusStore` with
    `InMemoryStatusStore` and `JsonFileStatusStore`; `SourceStatus`, `SourceState`.
  - `configure()`, `guarded()`, `source_statuses()`, `expect()`.
- Connectors (source name in parentheses):
  - `yahoo` (`yahoo`): chart, quotes, FX, search, screener; bulk closes
    (`yahoo-bulk` extra).
  - `coingecko` (`coingecko`), `polygon` (`polygon`), `finnhub` (`finnhub`),
    `alphavantage` (`alphavantage`), `exchangerate` (`exchangerate`).
  - `fear_greed`: CNN (`cnn_fear_greed`) and alternative.me (`alternative_me`).
  - `sp500` (`wikipedia`): S&P 500 constituents.
  - `marketaux` (`marketaux`): news.
  - `sec` (`sec`): company tickers, full-text search, Form 4, recent filings
    (`sec` extra).
  - `congress` (`congress_house`, `congress_senate`): periodic transaction
    reports (`congress` extra).
  - `arctic_shift` (`arctic_shift`): Reddit archive posts and comment trees.
  - `reddit.RedditOAuthClient` (`reddit`): OAuth listing client.
- Extras `yahoo-bulk`, `sec` and `congress`; `all` includes them.

### Changed

- `with_retry` retries only `RateLimited`, `SourceDown`, transport errors and
  timeouts; it no longer retries `httpx.HTTPStatusError`. It raises the last
  error itself (tenacity `reraise=True`), not `tenacity.RetryError`.
- Polymarket (Gamma and CLOB), GNews and Twitter use `SourceClient`, so they
  have pacing, retries and a circuit breaker.
- GNews 403 (the daily quota) is now `RateLimited(retry_after=3600)`, raised at
  once without retries (was `AuthenticationError`); GNews 401 is `AuthFailed`.
- Direct callers of the existing clients (Polymarket Gamma/CLOB, GNews, YouTube,
  Telegram, Reddit asyncpraw, PyTrends) that catch only `DataFetchError` now miss
  `RateLimited` (a `RateLimitError`) and `AuthFailed` (an `AuthenticationError`);
  these used to be flattened into `DataFetchError`. Catch `ConnectorError` (or
  `SourceError`) instead. Collectors handle failures as before: GNews, Polymarket
  and PyTrends return `status="failed"`, YouTube marks failed videos, Reddit and
  Telegram log and skip the subreddit or channel. `TwitterCollector` raises, as
  before, now with these classes. Exceptions to `status="failed"`:
  `PolymarketCollector.fetch_prices` catches each token's error (including
  `RateLimited`, `Blocked` and `SourceCoolingDown`) and a missing or non-numeric
  price or midpoint, logs a warning and leaves that token out (never a price of
  0). It returns `status="success"` with the tokens that were priced, or
  `status="failed"` with an `error` when no token was;
  `PyTrendsCollector` returns `status="success"` without the optional
  related-queries and by-region data when those requests fail.
- Source errors carry `.source`, `.status` and `.retry_after` (where known).
- Calls through the guard can raise `SourceCoolingDown` without a request.
- Breaker semantics: a cool-down never shortens; a `Retry-After` longer than the
  remaining cool-down extends it; while a cool-down is active, calls already in
  flight do not change the failure count, and only the half-open probe closes the
  breaker.
- A host paused for longer than `RetryPolicy.max_retry_after` (default 120 s)
  fails fast with `RateLimited(retry_after=...)` without a request. This counts
  on the breaker. Only a `RateLimited` pauses a host. The rate-limit reset
  headers (`x-ratelimit-reset`, `x-rate-limit-reset`, `ratelimit-reset`) set the
  wait only for a `RateLimited` (a 429, a status mapped to it, or one raised by
  `validate` without a wait of its own); `Retry-After` is honoured for every
  status. A `SourceDown` with a `Retry-After` up to `max_retry_after` waits that
  long and retries; a longer one is raised at once, without pausing the host.
- `SourceClient` built without `breaker=` looks up the registry's breaker on each
  call, so `configure()` after a client is built takes effect for it.
- `congress.user_agent(identity)` defaults to `app="connectors/0.2"` (was
  `"trender/0.1"`); pass `app=` to name your app.
- S&P 500 columns are read by header name (Symbol, Security, GICS Sector), not
  position.
- Per-item absence (a symbol without a price, an unknown coin or ticker, a
  Polygon endpoint outside the plan, raised as `AuthFailed`) does not count on the
  source's breaker. Shape errors and source-level signals (quota notes,
  rate-limit bodies) do.
- Challenge pages are detected by `cf-chl-`, `_cf_chl_opt`,
  `errors.edgesuite.net` and the titles "just a moment...", "access denied" and
  "attention required! | cloudflare". Cloudflare's `challenge-platform` path is
  not a marker, because it is injected into normal pages.

### Fixed

- Retries never ran for Polymarket, GNews, Twitter and YouTube. On YouTube the
  video metadata and channel listing calls retry (3 attempts), on rate limits
  and on yt-dlp server errors and timeouts (`SourceDown`).
- Removed the stray `@with_retry` on the YouTube client's `_apply_cookies`.
- `SourceStatus.from_dict` accepts `datetime` values (as database drivers return
  them; naive ones are UTC) and ISO strings ending in `Z` or `+00` on Python 3.10.
- `get_parsed` maps an `OSError` raised by `parse` (such as
  `datetime.fromtimestamp` on an absurd timestamp) to `BadData`.
- Telegram, asyncpraw Reddit, PyTrends and YouTube map timeouts and connection
  errors to `SourceDown` instead of `DataFetchError`. Telegram maps the whole
  flood family (`FloodPremiumWaitError`, `SlowModeWaitError`, ...) to
  `RateLimited` with its `.seconds`, and an unknown username (`ValueError` from
  `get_entity`) to `NotFound`. A PyTrends 5xx and yt-dlp "HTTP Error 5xx" are
  `SourceDown`.
- These are `BadData` inside the guarded call, so they count on the breaker: a
  Senate search page with rows but none readable; a House PTR body that is not a
  PDF (paper scans and damaged PDFs are still `readable=False`); a MarketAux page
  whose every article lacks a url, title or date; an S&P 500 table without the
  expected headers.
- House `fetch_index` keeps the reason (not a zip, no XML, not XML) in its error.
- Polygon `status: "DELAYED"` (plans without real-time data) is data, not
  `NotFound`.
- Arctic Shift waits out rate limits of up to 300 s, and skips a post without an
  `id` or `created_utc` with a warning instead of failing the page.
- `yahoo.download_closes` checks the `yahoo-bulk` extra before the guard, so a
  missing extra is not recorded on the `yahoo` breaker.

### Upgrade notes for apps

- Call `connectors.configure(store=...)` at startup with a database-backed
  `StatusStore`. The default store is in memory.
- Catch `ConnectorError` or `SourceError` where you call clients directly (see
  Changed).
- Navigator must remove its own 0.1 scale for `^TNX` and `^TYX`: the Yahoo
  connector applies it.
- Yahoo returns `currency=None` when Yahoo gives none. Navigator defaults it to
  USD itself.
- Quotes without a price raise `BadData`, never 0.

### Known limitations

- Telegram, YouTube, PyTrends and the asyncpraw `RedditCollector` have no
  breaker or pacing yet (planned for 0.2.1) and do not appear in
  `source_statuses()`. Telegram's `FloodWaitError` is account-wide, yet
  `TelegramCollector` logs it and moves on to the next channel. To honour it,
  call `TelegramClient.fetch_messages` per channel and stop on `RateLimited`.
- `sec.search_form4_filings` returns a plain list that may be capped by EDGAR's
  full-text search (a warning is logged). Use `search_filings`, whose
  `EftsResult.truncated` says so, when a complete window matters.

- `yahoo.download_closes`: yfinance may swallow rate limits per ticker, so
  `RateLimited` may not surface; throttled symbols then appear in `missing`.
  `BulkCloses` holds raw values (minor units such as agorot; `^TNX`/`^TYX`
  unscaled).
- `sec.recent_filings` (edgartools) is tested only against a fake. edgartools does
  its own HTTP, which bypasses the guard's pacing, and its own exception types may
  pass through unclassified.
- Senate eFD records one breaker outcome per request, so a run whose landing page
  succeeds but whose later steps are refused may never open the `congress_senate`
  breaker. Apps should stop the chamber for the run on `Blocked`.
- Reddit (`RedditOAuthClient`): after a rate limit asking for more than 120 s,
  later calls fail fast with `RateLimited` until the pause (at most 300 s) ends.
- Pre-existing tests: `tests/telegram/test_days_back.py` can fail under very slow
  full runs; 5 PyTrends tests fail with urllib3 2.x (`method_whitelist`).
