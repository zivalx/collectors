# Connectors

Framework-agnostic data collectors for social, news, market and filing sources, behind one [source guard](#source-guard). See [Connectors](#connectors) for the list and [CHANGELOG.md](CHANGELOG.md) for releases.

**Use this library to collect social media data from your own applications.** Pass in channels, subreddits, and keywords dynamically - credentials stay separate from collection targets.

## Features

- **Async-first**: All collectors use asyncio for concurrent operations
- **Type-safe**: Pydantic models for configuration and data
- **Modular**: Install only the collectors you need
- **Retry/backoff**: Built-in resilience for network failures
- **Rate limiting**: Respect API limits automatically
- **Two-tier configuration**: Separate credentials from collection targets
- **Dynamic configuration**: Pass subreddits, channels, time ranges from your app
- **Programmatic API**: Perfect for integration with FastAPI, Flask, Celery, etc.

## For External Applications

See **[API_REFERENCE.md](API_REFERENCE.md)** for complete documentation on using this as a library.

**Quick example:**

```python
# Your app dynamically configures collection
from connectors.reddit import RedditCollector, RedditClientConfig, RedditCollectSpec

async def collect_for_user(user_subreddits: List[str]):
    config = RedditClientConfig(
        client_id=os.environ["REDDIT_CLIENT_ID"],
        client_secret=os.environ["REDDIT_CLIENT_SECRET"],
        user_agent="MyApp/1.0"
    )

    spec = RedditCollectSpec(
        subreddits=user_subreddits,  # From your app/database
        max_posts_per_subreddit=50
    )

    collector = RedditCollector(config)
    return await collector.fetch(spec)  # Returns List[RedditPost]

# Use in your app
posts = await collect_for_user(["python", "programming"])
```

## Installation

Pin a release tag:

```bash
pip install "connectors @ git+https://github.com/zivalx/collectors@v0.3.0"

# with extras
pip install "connectors[reddit,yahoo-bulk,sec,congress] @ git+https://github.com/zivalx/collectors@v0.3.0"
```

```bash
# Install specific connectors
pip install connectors[reddit]
pip install connectors[youtube,twitter]

# Install all connectors
pip install connectors[all]

# Development install
git clone https://github.com/yourusername/connectors
cd connectors
pip install -e .[all,dev]
```

## Connectors

The source name is what `.source` on an error reports. Only calls made through the
guard (`SourceClient` or `guarded()`) appear in `source_statuses()`:
`RedditCollector` (asyncpraw), Telegram, YouTube and PyTrends have no breaker and
do not appear there, and their unclassified `DataFetchError`s have no `.source`.

| Package (`connectors.…`) | Entry points | Source name | Extra |
|---|---|---|---|
| `reddit` | `RedditCollector` (asyncpraw, not breaker-guarded); `RedditOAuthClient` | `reddit` | `reddit` (collector only) |
| `arctic_shift` | `ArcticShiftClient` | `arctic_shift` | |
| `telegram` | `TelegramCollector` (not breaker-guarded) | `telegram` | `telegram` |
| `youtube` | `YouTubeCollector` (not breaker-guarded) | `youtube` | `youtube` |
| `pytrends` | `PyTrendsCollector` (not breaker-guarded) | `pytrends` | `pytrends` |
| `twitter` | `TwitterCollector` | `twitter` | |
| `gnews` | `GNewsCollector` | `gnews` | |
| `marketaux` | `MarketauxClient` | `marketaux` | |
| `polymarket` | `PolymarketCollector`; `gamma_client.GammaClient`, `clob_client.CLOBClient` | `polymarket` | |
| `yahoo` | `YahooClient`; `download_closes` | `yahoo`, `yahoo_screener`, `yahoo_search` | `yahoo-bulk` (`download_closes` only) |
| `coingecko` | `CoinGeckoClient` | `coingecko` | |
| `polygon` | `PolygonClient` | `polygon` | |
| `finnhub` | `FinnhubClient` | `finnhub` | |
| `alphavantage` | `AlphaVantageClient` | `alphavantage` | |
| `exchangerate` | `ExchangeRateClient` | `exchangerate` | |
| `fear_greed` | `CnnFearGreedClient`, `AlternativeMeClient` | `cnn_fear_greed`, `alternative_me` | |
| `sp500` | `fetch_sp500_constituents` | `wikipedia` | |
| `sec` | `SecClient`; `recent_filings` | `sec`, `sec_data` | `sec` (`recent_filings` only) |
| `congress` | `HouseClient`, `SenateSession` | `congress_house`, `congress_senate` | `congress` (House PDFs) |

`connectors[all]` installs every extra. The market, reference, filing and archive
clients have no collector wrapper: they return typed records or raise.

```python
from connectors.yahoo import YahooClient

async with YahooClient() as yahoo:
    batch = await yahoo.get_quotes(["AAPL", "TEVA.TA", "^TNX"])
    print(batch.quotes, batch.failures)  # failures: symbol -> error class name
```

`get_chart(symbol, start=day)` also reports `Chart.splits` (`day` in the
exchange's zone, `ratio` 2.0 for 2:1, 0.125 for 1:8), as Yahoo lists them: some
spin-offs appear as odd ratios. Only the splits of the requested window are
there: leave `end` open to get every later split. A chart read with `range_=`
has none.

### SEC company data

```python
from connectors.sec import SecClient, SecClientConfig

async with SecClient(SecClientConfig(identity=identity)) as sec:  # "Name email"
    facts = await sec.get_company_facts(320193, {"Assets", "EarningsPerShareDiluted"})
    company = await sec.get_submissions(320193, older=True)
```

Both need an identity and report to the source `sec_data`. `tags` picks tag
names in every taxonomy; without it every figure is returned. Figures are as
filed, in the order SEC lists them: `value` is a `Decimal`, `start` is
`None` for a balance-sheet item, and a period filed again appears again with its
own `filed` day. `NotFound` means SEC has no tagged figures for the number. A row
that cannot be read is skipped and logged; more than 3 such rows that are also
over 1% of the rows read are `BadData`, as is a list with no readable row. A missing older page of submissions is
`Incomplete`.

## Source guard

Sources marked "not breaker-guarded" above raise these error classes but have no
pacing or circuit breaker from the guard.

### Errors

All subclass `SourceError` (a `ConnectorError`) and carry `.source`, `.status`
and `.retry_after`.

| Class | Typical cause | Retried? | Trips breaker? |
|---|---|---|---|
| `RateLimited` (`RateLimitError`) | 429, quota note, long host pause | yes | yes |
| `SourceDown` (`DataFetchError`) | 5xx, 408, timeout, connection error | yes | yes |
| `Blocked` (`DataFetchError`) | 403, 418, 451, challenge page, redirect loop | no | yes |
| `AuthFailed` (`AuthenticationError`) | 401, rejected key | no | yes |
| `BadData` (`DataFetchError`) | invalid JSON, unexpected shape, other 4xx | no | yes |
| `NotFound` (`DataFetchError`) | 404, 410, unknown symbol | no | no (counts as success) |
| `Incomplete` (`DataFetchError`) | fewer records than `expect()` requires | no | no |
| `SourceCoolingDown` (`DataFetchError`) | breaker open; no request was made | no | no |

These are the defaults; a source may map a status differently (SEC and GNews 403,
Arctic Shift 422 and MarketAux 402 are `RateLimited`). "Trips breaker" is for
errors raised by the guarded call: an absence judged for one item afterwards (a
symbol without a price) does not count.

### SourceClient

```python
from connectors import SourceClient, SourceCoolingDown, SourceError

async with SourceClient(
    "example", per_second=2, secrets=[api_key], timeout=10
) as http:
    try:
        names = await http.get_parsed(
            "https://api.example.com/items",
            lambda data: [item["name"] for item in data["items"]],  # wrong shape: BadData
            params={"apikey": api_key},
        )
    except SourceCoolingDown as error:
        print("skipped until", error.until)
    except SourceError as error:
        print(error.source, type(error).__name__, error.retry_after)
```

`request`, `get`, `post`, `get_json`, `get_parsed` and `get_parsed_in_thread`
(a large body, parsed from bytes off the event loop) share one retry loop
(`RetryPolicy`: 3 attempts, 1 s doubling to 30 s, 20% jitter). Only
`RateLimited` and `SourceDown` are retried. A `Retry-After` or host pause above
`max_retry_after` (120 s) is not waited out. Only a `RateLimited` pauses the host
for other callers, and only a `RateLimited` takes its wait from the rate-limit
reset headers (`x-ratelimit-reset` and kin), which some sources send on every
response. For a library that does its own HTTP, use `await guarded("name", call)`.

### Circuit breaker

One per source name, shared by the process. Defaults (`BreakerPolicy`): it opens
after 5 consecutive failures, cools down for 60 s, doubling with each further
failure up to 6 h, then lets one probe through. Success closes it. A cool-down
never shortens.

### StatusStore

The default store is in memory. Call `configure` once at startup to persist
breaker state and share it between processes; clients built before it use the
new breakers from their next call. Implement three async methods:

```python
from connectors import SourceStatus, configure

class DbStatusStore:
    async def load(self, source: str) -> SourceStatus | None:
        row = await db.get_status(source)  # your database
        return None if row is None else SourceStatus.from_dict(row)

    async def save(self, status: SourceStatus) -> None:
        await db.upsert_status(status.source, status.to_dict())

    async def load_all(self) -> list[SourceStatus]:
        return [SourceStatus.from_dict(row) for row in await db.all_statuses()]

configure(store=DbStatusStore())
```

`from_dict` takes a row whose times are `datetime` values (naive ones are UTC) or
ISO strings. For local scripts there is `JsonFileStatusStore(path)`. Store errors
are logged and do not fail the call.

### expect()

```python
from connectors import expect

# Incomplete if fewer than 90% of 503 rows; fraction= changes the 0.9.
expect(rows, min_fraction_of=503, source="example", what="quotes")
expect(rows, min_count=1)
```

### source_statuses()

Every source in the store or used by this process, for a `/health/deep` endpoint:

```python
from connectors import source_statuses

@app.get("/health/deep")
async def health_deep():
    return [status.to_dict() for status in await source_statuses()]
```

`state` is `ok`, `down` (failing, no active cool-down) or `cooling_down`.

## Quick Start

### Reddit

```python
import asyncio
import os
from connectors.reddit import RedditCollector, RedditClientConfig, RedditCollectSpec

async def main():
    # Configuration (credentials - set once, reuse many times)
    config = RedditClientConfig(
        client_id=os.environ["REDDIT_CLIENT_ID"],
        client_secret=os.environ["REDDIT_CLIENT_SECRET"],
        user_agent="MyApp/1.0"
    )

    # Collection specification (what to collect - varies per request)
    spec = RedditCollectSpec(
        subreddits=["python", "programming"],
        sort="hot",
        max_posts_per_subreddit=50,
        include_comments=True
    )

    # Fetch data
    collector = RedditCollector(config)
    posts = await collector.fetch(spec)

    # Use the data
    for post in posts:
        print(f"{post.title} by {post.author}")
        print(f"  Score: {post.score}, Comments: {post.num_comments}")

asyncio.run(main())
```

### YouTube

```python
import asyncio
import os
from connectors.youtube import YouTubeCollector, YouTubeClientConfig, YouTubeCollectSpec

async def main():
    # Configuration
    config = YouTubeClientConfig(
        whisper_model="base",
        use_transcript_api=True,  # Try YouTube API first, Whisper fallback
        transcript_languages=["iw", "he", "en"],  # Hebrew (iw/he) then English (None = auto-detect all)
        max_video_length=3600  # 1 hour max
    )

    # Collect from channels
    spec = YouTubeCollectSpec(
        channels=["@Veritasium", "@VSauce"],
        max_videos_per_channel=5,
        days_back=7
    )

    # Or from specific URLs
    # spec = YouTubeCollectSpec(
    #     urls=["https://youtube.com/watch?v=dQw4w9WgXcQ"]
    # )

    collector = YouTubeCollector(config)
    videos = await collector.fetch(spec)

    for video in videos:
        print(f"{video.title} ({video.duration}s)")
        print(f"  Transcript source: {video.transcript_source}")
        print(f"  Transcript: {video.transcript[:100]}...")

asyncio.run(main())
```

### Telegram

```python
import asyncio
import os
from connectors.telegram import TelegramCollector, TelegramClientConfig, TelegramCollectSpec

# Define auth callbacks for non-interactive authentication
async def get_code():
    return input("Enter 2FA code: ")

async def get_password():
    return input("Enter password: ")

async def main():
    # Configuration with auth callbacks
    config = TelegramClientConfig(
        api_id=os.environ["TELEGRAM_API_ID"],
        api_hash=os.environ["TELEGRAM_API_HASH"],
        phone="+1234567890",
        auth_code_callback=get_code,
        auth_password_callback=get_password
    )

    # Collection specification
    spec = TelegramCollectSpec(
        channels=["channel1", "channel2"],
        max_messages_per_channel=200,
        include_replies=True
    )

    collector = TelegramCollector(config)
    messages = await collector.fetch(spec)

    for msg in messages:
        print(f"[{msg.channel}] {msg.text}")
        if msg.replies:
            print(f"  {len(msg.replies)} replies")

asyncio.run(main())
```

### Twitter

```python
import asyncio
import os
from connectors.twitter import TwitterCollector, TwitterClientConfig, TwitterCollectSpec

async def main():
    # Configuration
    config = TwitterClientConfig(
        bearer_token=os.environ["TWITTER_BEARER_TOKEN"]
    )

    # Collection specification
    spec = TwitterCollectSpec(
        query="python OR programming",
        max_results=100
    )

    collector = TwitterCollector(config)
    tweets = await collector.fetch(spec)

    for tweet in tweets:
        print(f"@{tweet.author_id}: {tweet.text}")
        print(f"  Likes: {tweet.like_count}, Retweets: {tweet.retweet_count}")

asyncio.run(main())
```

### Google Trends (PyTrends)

```python
import asyncio
from connectors.pytrends import PyTrendsCollector, PyTrendsClientConfig, PyTrendsCollectSpec

async def main():
    # Configuration (no API key required)
    config = PyTrendsClientConfig(
        timeout=30,
        retries=3
    )

    # Collection specification
    spec = PyTrendsCollectSpec(
        keywords=["bitcoin", "ethereum"],
        timeframe="today 3-m",  # Last 3 months
        geo="US",  # United States (empty for worldwide)
        include_related_queries=True,
        include_interest_by_region=False
    )

    collector = PyTrendsCollector(config)
    result = await collector.fetch(spec)

    if result.status == "success":
        # Process trend data
        for trend in result.interest_over_time:
            print(f"{trend.date}: {trend.keyword} = {trend.interest}")

        # Show related queries
        for keyword, queries in result.related_queries_top.items():
            print(f"\nTop queries for '{keyword}':")
            for query in queries[:5]:
                print(f"  - {query.query} ({query.value})")
    else:
        print(f"Error: {result.error}")

asyncio.run(main())
```

### GNews API

```python
import asyncio
import os
from connectors.gnews import GNewsCollector, GNewsClientConfig, GNewsCollectSpec

async def main():
    # Configuration
    config = GNewsClientConfig(
        api_key=os.environ["GNEWS_API_KEY"],  # Get from https://gnews.io
        timeout=30
    )

    # Collection specification
    spec = GNewsCollectSpec(
        query="bitcoin OR cryptocurrency",  # Boolean operators supported
        language="en",  # en, es, fr, de, it, pt, ru, zh, ja, ko, ar, hi
        max_results=10,  # Max 100 per request
        sort_by="publishedAt"  # publishedAt or relevance
        # category="technology",  # Optional: technology, business, sports, etc.
        # country="us",  # Optional: us, gb, ca, au, de, fr, etc.
    )

    collector = GNewsCollector(config)
    result = await collector.fetch(spec)

    if result.status == "success":
        for article in result.articles:
            print(f"{article.title}")
            print(f"  Source: {article.source_name}")
            print(f"  Published: {article.published_at}")
            print(f"  URL: {article.url}")
    else:
        print(f"Error: {result.error}")
        # Note: GNews free tier allows 100 requests per day

asyncio.run(main())
```

## Configuration Pattern

All connectors follow a **two-tier configuration pattern**:

### 1. ClientConfig (Library-Owned)

Contains **only credentials and HTTP settings**. Set once, reused for multiple collections.

```python
RedditClientConfig(
    client_id="...",       # Credentials
    client_secret="...",
    user_agent="...",
    timeout=30,            # HTTP settings
    rate_limit=60          # Requests per minute
)
```

- ✅ **Contains**: Credentials, timeouts, rate limits
- ❌ **Does NOT contain**: Subreddits, channels, queries (those are runtime inputs)

### 2. CollectSpec (App-Owned, Runtime)

Describes **what to collect** on each request. Varies per collection.

```python
RedditCollectSpec(
    subreddits=["python", "programming"],  # WHAT to collect
    sort="hot",
    max_posts_per_subreddit=20,
    include_comments=True
)
```

- Passed to `collector.fetch(spec)`
- Serializable (can be loaded from YAML/JSON)
- Different apps can use different specs with the same config

### Why This Pattern?

- **Security**: Credentials stay separate from collection targets
- **Reusability**: One config, many specs
- **Serializability**: Specs can be stored in config files, credentials in environment variables

## Public API Contract

All collectors expose a consistent interface:

```python
# 1. Initialize with credentials
collector = SomeCollector(config)

# 2. Fetch with runtime specification
results = await collector.fetch(spec)

# 3. Get typed Pydantic models
for item in results:
    print(item.field)  # Fully typed!
```

## Architecture

Each connector consists of:

- **`models.py`**: Pydantic models for config and data
- **`client.py`**: Low-level API wrapper
- **`collector.py`**: High-level orchestration (public API)
- **`utils.py`**: Helper functions (YouTube only)

## Error Handling

All connectors raise typed exceptions:

The source errors are listed under [Source guard](#errors). They subclass the
classes below. Catch `ConnectorError` to cover all of them.

```python
from connectors.common.exceptions import (
    AuthenticationError,     # Invalid credentials
    RateLimitError,          # API rate limit exceeded
    DataFetchError,          # Network/API error
    InvalidConfigError,      # Invalid configuration
    ConnectorError,          # Base class
)
from connectors.gnews import GNewsClientConfig
from connectors.gnews.client import GNewsClient

try:
    async with GNewsClient(GNewsClientConfig(api_key=api_key)) as client:
        data = await client.search(q="bitcoin")
except AuthenticationError:
    print("Invalid credentials!")
except RateLimitError:
    print("Rate limit exceeded, wait before retrying")
except ConnectorError as e:
    print(f"Fetch failed: {e}")
```

## Retry and Rate Limiting

Built-in retry logic with exponential backoff:

```python
from connectors.common.http import with_retry

@with_retry(max_attempts=5, min_wait=1, max_wait=10)
async def my_api_call():
    # Retries RateLimited, SourceDown, transport errors and timeouts
    ...
```

Rate limiting to respect API limits:

```python
from connectors.common.http import RateLimiter

limiter = RateLimiter(requests_per_minute=60)
async with limiter:
    # Makes API call
    ...
```

## YouTube: Transcript Sources

The YouTube connector tries multiple transcript methods:

1. **YouTube Transcript API** (fast, free, if available)
2. **Whisper transcription** (slower, uses CPU, always works)

The `transcript_source` field tells you which method was used:

```python
videos = await collector.fetch(spec)
for video in videos:
    if video.transcript_source == 'youtube_api':
        print("Used YouTube API (free captions)")
    elif video.transcript_source == 'whisper':
        print("Used Whisper (audio transcription)")
```

## Telegram: Non-Interactive Authentication

Telegram uses callbacks for 2FA instead of blocking `input()` calls:

```python
# For production: fetch codes from SMS gateway API
async def get_code():
    response = await sms_gateway.fetch_latest_code()
    return response.code

async def get_password():
    return os.environ["TELEGRAM_2FA_PASSWORD"]

config = TelegramClientConfig(
    api_id="...",
    api_hash="...",
    phone="+1234567890",
    auth_code_callback=get_code,        # Custom code retrieval
    auth_password_callback=get_password  # Custom password retrieval
)
```

This pattern allows:

- ✅ Automated authentication
- ✅ Testable code (mock callbacks)
- ✅ Integration with SMS gateways

## Development

```bash
# Clone repository
git clone https://github.com/yourusername/connectors
cd connectors

# Install with dev dependencies
pip install -e .[all,dev]

# Run tests
pytest

# Run with coverage
pytest --cov=src/connectors --cov-report=term-missing

# Format code
black src/ tests/

# Lint
ruff check src/ tests/

# Type check
mypy src/
```

## Testing

Each connector has comprehensive tests:

```bash
# Run all tests
pytest

# Run specific connector tests
pytest tests/reddit/
pytest tests/youtube/

# Run with verbose output
pytest -v
```

## Dependencies

### Core (always installed)

- `pydantic>=2.4.0` - Data validation
- `tenacity>=8.0.0` - Retry logic
- `httpx>=0.24.0` - Async HTTP client

### Optional (per connector)

- **Reddit**: `asyncpraw>=7.7.0`
- **Telegram**: `telethon>=1.34.0`
- **Yahoo bulk closes** (`yahoo-bulk`): `yfinance>=0.2.66`, `pandas>=2.0.0`
- **SEC recent filings** (`sec`): `edgartools>=3.0.0`
- **Congress** (`congress`): `pypdf>=5.0`
- **YouTube**: `yt-dlp>=2024.12.0`, `youtube-transcript-api>=0.6.0`, `faster-whisper>=1.1.0`
- **Twitter**: No additional deps (uses httpx from core)
- **PyTrends**: `pytrends>=4.9.0`, `pandas>=2.0.0`
- **GNews**: No additional deps (uses httpx from core)

## What This Library Does NOT Do

This library focuses on **data collection only**. It does NOT:

- ❌ Persist data to databases
- ❌ Provide web APIs (FastAPI, Flask, etc.)
- ❌ Read environment variables (you pass credentials)
- ❌ Normalize data across platforms (raw platform data)

**Your application** handles:

- Database persistence
- API endpoints
- Environment variable loading
- Cross-platform normalization
- Post-processing (LLM, analytics, etc.)

## Migration from Existing Apps

### From Trender

**Before**:

```python
from config import config
from app.services.reddit_collector import RedditDataCollector

collector = RedditDataCollector(config)
posts = await collector.collect_data()
```

**After**:

```python
from connectors.reddit import RedditCollector, RedditClientConfig, RedditCollectSpec

config = RedditClientConfig(
    client_id=os.environ["REDDIT_CLIENT_ID"],
    client_secret=os.environ["REDDIT_CLIENT_SECRET"],
    user_agent="MyApp/1.0"
)
spec = RedditCollectSpec(subreddits=["python"], sort="hot")
collector = RedditCollector(config)
posts = await collector.fetch(spec)  # Note: fetch() not collect_data()
```

## License

MIT License - see [LICENSE](LICENSE) file.

## Contributing

Contributions welcome! Please:

1. Fork the repository
2. Create a feature branch
3. Add tests for new features
4. Ensure all tests pass (`pytest`)
5. Format code (`black src/ tests/`)
6. Submit a pull request

## Support

- **Issues**: https://github.com/yourusername/connectors/issues
- **Documentation**: https://connectors.readthedocs.io
- **Discussions**: https://github.com/yourusername/connectors/discussions
