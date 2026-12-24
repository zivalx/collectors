# Shared source layer: every outside data source goes through `collectors`

Status: approved by the owner on 2026-12-24

## Why

The `collectors` repo (package `connectors`) is meant to do all the work of talking to outside data sources for
trender, Navigator and ai-digest. That never happened:

- Only ai-digest really installs it.
- trender calls it for Polymarket, Twitter and the Telegram reader, but its Docker image never installs it. Those
  collectors skip themselves and still report success.
- Navigator doesn't use it at all.
- Yahoo, SEC, Congress, GNews, CoinGecko, FX, Wikipedia and Arctic Shift clients were written inside each app as
  features were added, with near-copies of the retry logic.

The result, seen live in December 2026:

- **Failures are hidden.** Jobs swallow errors and report success. Navigator's IL movers job overwrote its good stale
  copy with an empty list.
- **Thin or partial data is saved.** Navigator breadth cached 100% / 0% from a partial download. Missing prices are
  stored as 0. An empty Senate response counts as success.
- **Outages are hammered.** No component has a cool-down that survives a restart.
- **The same error is handled differently everywhere.** A 403 is retried in one client, fatal in another and an
  auth failure in a third. Nothing understands a Cloudflare 530 or a redirect loop.
- **The local scripts are invisible and fragile.** The Reddit archive scripts die on reboot and report nowhere.

## Goal

One place owns "how we talk to outside sources": transport, pacing, retries, error meaning, cool-downs and decoding
each source's format. The apps own only what the data *means* to them.

### Non-goals
- Not a service. It stays a Python library imported in-process; no new container.
- No change to what data the apps store or show, except refusing bad data that is stored today.

## Boundary: in `collectors` vs. stays in the app

**Moves into `collectors`: every inbound read from a third party.**

| Area | Sources |
|---|---|
| Market data | Yahoo: chart, quote, screener, search, `{CCY}=X` FX, daily bars, bulk `yfinance` download. CoinGecko, Polygon, Finnhub, Alpha Vantage, ExchangeRate-API |
| Indicators and reference | CNN Fear & Greed, alternative.me, Wikipedia S&P 500 list |
| Filings and government | SEC: EFTS, Archives, the ticker list and its `edgartools` use. House Clerk PTRs, Senate eFD (including PTR parsing: it decodes the source's own format) |
| News and social | GNews, MarketAux, Reddit OAuth, Arctic Shift (posts and comments), Polymarket, Twitter, Telegram channel reader, YouTube, PyTrends (most already live here) |

Source quirks belong to the source's connector, not the app:
- Yahoo's minor units (ILA/GBp/ZAc) and the ×10 yield tickers.
- Yahoo `chart.error` meaning "no data".
- SEC's User-Agent rule.
- The Senate agreement step.

**Stays in the apps, with the reason:**

| Stays out | Why |
|---|---|
| Choice of provider and fallback order (e.g. Navigator: Yahoo, then Polygon, then Finnhub, then DB) | Policy differs per app; `collectors` offers each provider, and the app picks the order |
| What the data means: EOD rules, trade dates, alerts, scoring, storage | App domain logic |
| LLM calls (Anthropic, OpenAI, `claude -p`) | Processing, not a data source. Budgets, prompts and the existing abort rule are app logic |
| Outbound Telegram alert sending | It sends, it doesn't collect, and delivery guarantees are app-specific. It may become a shared notifier later, separately |
| App-to-app APIs (Navigator export, ai-digest push to trender) | Our own contracts, already schema-checked on both ends |

## What `connectors.common` gains (the source guard)

1. **One error vocabulary**, raised by every connector:
   - `RateLimited(retry_after)`: 429 and quota replies.
   - `Blocked`: 403, challenge pages, redirect loops, geo blocks.
   - `SourceDown`: 5xx, 530, timeouts, connection errors.
   - `NotFound`.
   - `AuthFailed`.
   - `BadData`: shape or schema wrong.
   - `Incomplete`: too little data.

   All of these subclass the existing `ConnectorError`.
2. **One HTTP client for every connector:**
   - timeouts;
   - retries with jitter, only for `RateLimited` and `SourceDown`;
   - honours `Retry-After` and `x-ratelimit-reset`;
   - per-host pacing, shared across the process;
   - redirect-loop detection;
   - secrets redacted from errors.
3. **A circuit breaker per source:**
   - After N consecutive failures the source cools down, with growing waits capped at 6 h.
   - The next call raises `SourceCoolingDown` at once, with no network call.
   - When the wait ends, one probe call is allowed through.
   - State lives behind a small `StatusStore` interface: in-memory by default, and each app supplies a database-backed
     store so the cool-down survives restarts.
4. **A completeness check** connectors and callers use before anything is stored, e.g.
   `expect(rows, min_count=..., min_fraction_of=expected)`. It raises `Incomplete`, so the caller keeps the last good
   value.
5. **A source status snapshot** for health pages, per source:
   - state (ok / cooling down / down);
   - last success;
   - last failure class and time;
   - consecutive failures;
   - cool-down end.
6. **Releases:** semantic version tags and a CHANGELOG. Apps pin a tag.

## How the apps use it

- **Installation, the same for all three:**
  - each app pins a `collectors` tag;
  - one shared script puts that tagged copy into the Docker build context (generalising what ai-digest does today);
  - the repo is public, so a pinned `git+https` install is the fallback if the copy step proves awkward.
- **Each app adds:**
  - a `source_status` table that implements `StatusStore`;
  - a `sources` section in `/health/deep`, non-critical by default; an app can mark a source critical;
  - honest job results: a job whose sources failed or came back `Incomplete` records partial or failed, never
    success.
- **Each app deletes its own clients** (Navigator `providers/*`, trender `market_data/*`, `congress/http.py`,
  `discovery` HTTP code, etc.) and calls the connectors through a thin adapter.
- **Completeness rules that must exist after the move:**
  - breadth: price data for at least 90% of constituents, otherwise keep the old value;
  - movers: an empty or failed scan never replaces the stale copy;
  - a quote with no price is an error, never 0;
  - Senate: an empty listing during the filing season is reported, not silently accepted;
  - SEC ticker list: an empty list never replaces the map.
- **The local Arctic Shift scripts** become thin command-line wrappers over the Arctic Shift connector. They run
  under launchd, so they survive reboots, and write their source status to a file that the e2e check reads.
- **A committed e2e check script** in `_local-stack` checks health, routes, logs and per-source status in one run.

## Order of work

1. **`collectors`:** the source guard first, then the market-data, reference, filings/government and Arctic Shift
   connectors, then fixes to the existing social connectors (e.g. Polymarket's retry, which never runs today). Tag a
   release. Every connector gets tests against recorded responses, with no live network in tests.
2. **The apps, in parallel and one session each,** once the tag exists:
   - Navigator: providers, breadth, FX, indicators, news;
   - trender: Yahoo, SEC, Congress, GNews, Reddit, Polymarket and social, plus the image fix;
   - ai-digest: bump the pin, adopt the status store and health section.
3. **`_local-stack`:** the scripts on launchd plus the e2e check script.

Each app keeps working on its old code until its own change is merged, and each app change is one PR. The behaviour
users see stays the same except where bad data is now refused.

## Risks

- **Navigator's quote path is the riskiest move.** It covers fallback order, unit normalisation and caching. It is
  covered by the existing tests, plus new tests that pin today's normalisation output.
- **Library upgrades could break an app.** Apps pin tags, so an upgrade happens only when that app bumps the pin.
- **Size.** This is a multi-week program, not a patch. Step 1 alone touches about 12 connectors.
