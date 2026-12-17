# Polymarket Connector Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a shared Polymarket API connector in the collectors repo, covering market discovery (Gamma API), pricing/orderbook data (CLOB API), trade history, and event lifecycle tracking.

**Architecture:** Two low-level clients (`GammaClient` for market discovery, `CLOBClient` for trading data) behind a single `PolymarketCollector` with four fetch methods. Follows the existing connector pattern: models → client → collector → __init__.

**Tech Stack:** Python 3.10+, httpx (async HTTP), pydantic (models/validation), tenacity (retry via common/http.py), pytest + pytest-asyncio (testing)

---

### Task 1: Models — Config and Collect Specs

**Files:**
- Create: `src/connectors/polymarket/__init__.py`
- Create: `src/connectors/polymarket/models.py`
- Test: `tests/polymarket/__init__.py`
- Test: `tests/polymarket/test_models.py`

- [ ] **Step 1: Create test file with config and spec validation tests**

Create `tests/polymarket/__init__.py` (empty) and `tests/polymarket/test_models.py`:

```python
"""Tests for Polymarket connector models."""

import pytest
from datetime import datetime


class TestPolymarketClientConfig:
    """Test Polymarket client configuration."""

    def test_defaults(self):
        from connectors.polymarket.models import PolymarketClientConfig

        config = PolymarketClientConfig()
        assert config.gamma_base_url == "https://gamma-api.polymarket.com"
        assert config.clob_base_url == "https://clob.polymarket.com"
        assert config.timeout == 30
        assert config.rate_limit is None

    def test_custom_values(self):
        from connectors.polymarket.models import PolymarketClientConfig

        config = PolymarketClientConfig(timeout=60, rate_limit=30)
        assert config.timeout == 60
        assert config.rate_limit == 30

    def test_frozen(self):
        from connectors.polymarket.models import PolymarketClientConfig

        config = PolymarketClientConfig()
        with pytest.raises(Exception):
            config.timeout = 99


class TestMarketCollectSpec:
    """Test market discovery spec."""

    def test_defaults(self):
        from connectors.polymarket.models import MarketCollectSpec

        spec = MarketCollectSpec()
        assert spec.active is True
        assert spec.closed is False
        assert spec.limit == 100
        assert spec.offset == 0
        assert spec.query is None
        assert spec.tag is None
        assert spec.order is None

    def test_custom_values(self):
        from connectors.polymarket.models import MarketCollectSpec

        spec = MarketCollectSpec(
            query="bitcoin",
            tag="crypto",
            active=True,
            closed=False,
            order="volume",
            ascending=False,
            limit=50,
            offset=10,
        )
        assert spec.query == "bitcoin"
        assert spec.tag == "crypto"
        assert spec.limit == 50
        assert spec.offset == 10

    def test_validate_order(self):
        from connectors.polymarket.models import MarketCollectSpec

        for order in ["volume", "liquidity", "created_at", "end_date"]:
            spec = MarketCollectSpec(order=order)
            assert spec.order == order

        with pytest.raises(ValueError):
            MarketCollectSpec(order="invalid")

    def test_limit_constraints(self):
        from connectors.polymarket.models import MarketCollectSpec

        with pytest.raises(ValueError):
            MarketCollectSpec(limit=0)
        with pytest.raises(ValueError):
            MarketCollectSpec(limit=501)


class TestPriceCollectSpec:
    """Test price/orderbook spec."""

    def test_requires_token_ids(self):
        from connectors.polymarket.models import PriceCollectSpec

        spec = PriceCollectSpec(token_ids=["abc123"])
        assert spec.token_ids == ["abc123"]

    def test_empty_token_ids_rejected(self):
        from connectors.polymarket.models import PriceCollectSpec

        with pytest.raises(ValueError):
            PriceCollectSpec(token_ids=[])

    def test_include_orderbook_default(self):
        from connectors.polymarket.models import PriceCollectSpec

        spec = PriceCollectSpec(token_ids=["abc"])
        assert spec.include_orderbook is False


class TestTradeHistorySpec:
    """Test trade history spec."""

    def test_requires_token_id(self):
        from connectors.polymarket.models import TradeHistorySpec

        spec = TradeHistorySpec(token_id="abc123")
        assert spec.token_id == "abc123"

    def test_optional_dates(self):
        from connectors.polymarket.models import TradeHistorySpec

        now = datetime.now()
        spec = TradeHistorySpec(token_id="abc", from_date=now, to_date=now)
        assert spec.from_date == now

    def test_interval_validation(self):
        from connectors.polymarket.models import TradeHistorySpec

        for interval in ["1h", "6h", "1d", "1w", "max"]:
            spec = TradeHistorySpec(token_id="abc", interval=interval)
            assert spec.interval == interval

        with pytest.raises(ValueError):
            TradeHistorySpec(token_id="abc", interval="5m")

    def test_fidelity_default(self):
        from connectors.polymarket.models import TradeHistorySpec

        spec = TradeHistorySpec(token_id="abc")
        assert spec.fidelity is None
        assert spec.interval == "1d"


class TestEventCollectSpec:
    """Test event lifecycle spec."""

    def test_by_event_id(self):
        from connectors.polymarket.models import EventCollectSpec

        spec = EventCollectSpec(event_id="123")
        assert spec.event_id == "123"
        assert spec.include_markets is True

    def test_by_slug(self):
        from connectors.polymarket.models import EventCollectSpec

        spec = EventCollectSpec(slug="us-election-2026")
        assert spec.slug == "us-election-2026"

    def test_list_defaults(self):
        from connectors.polymarket.models import EventCollectSpec

        spec = EventCollectSpec()
        assert spec.limit == 100
        assert spec.offset == 0
        assert spec.active is True
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd /Users/ziv.a/repos_/collectors/collectors && python -m pytest tests/polymarket/test_models.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'connectors.polymarket'`

- [ ] **Step 3: Create the models module**

Create `src/connectors/polymarket/__init__.py` (empty for now) and `src/connectors/polymarket/models.py`:

```python
"""Pydantic models for Polymarket API connector."""

from pydantic import BaseModel, Field, field_validator
from typing import List, Optional
from datetime import datetime
from connectors.common.config import BaseClientConfig, BaseCollectSpec


class PolymarketClientConfig(BaseClientConfig):
    """Polymarket API client settings.

    No API key needed for read-only access.
    Gamma API: market discovery, events, search.
    CLOB API: prices, orderbooks, trades, history.
    """

    gamma_base_url: str = Field(
        default="https://gamma-api.polymarket.com",
        description="Gamma API base URL",
    )
    clob_base_url: str = Field(
        default="https://clob.polymarket.com",
        description="CLOB API base URL",
    )


class MarketCollectSpec(BaseCollectSpec):
    """Specification for discovering/searching Polymarket markets."""

    query: Optional[str] = Field(default=None, description="Search keyword")
    tag: Optional[str] = Field(default=None, description="Category tag filter")
    active: bool = Field(default=True, description="Filter active markets")
    closed: bool = Field(default=False, description="Include closed markets")
    order: Optional[str] = Field(
        default=None,
        description="Sort field: volume, liquidity, created_at, end_date",
    )
    ascending: bool = Field(default=False, description="Sort direction")
    limit: int = Field(default=100, ge=1, le=500, description="Page size")
    offset: int = Field(default=0, ge=0, description="Pagination offset")

    @field_validator("order")
    @classmethod
    def validate_order(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        allowed = ["volume", "liquidity", "created_at", "end_date"]
        if v not in allowed:
            raise ValueError(f"order must be one of {allowed}")
        return v


class PriceCollectSpec(BaseCollectSpec):
    """Specification for fetching prices and orderbooks."""

    token_ids: List[str] = Field(
        ..., min_length=1, description="CLOB token IDs to fetch prices for"
    )
    include_orderbook: bool = Field(
        default=False, description="Also fetch full orderbook depth"
    )


class TradeHistorySpec(BaseCollectSpec):
    """Specification for fetching price history time-series."""

    token_id: str = Field(..., min_length=1, description="CLOB token ID")
    interval: str = Field(default="1d", description="Time interval: 1h, 6h, 1d, 1w, max")
    fidelity: Optional[int] = Field(
        default=None, description="Granularity in minutes (e.g., 60=hourly)"
    )
    from_date: Optional[datetime] = Field(default=None, description="Start timestamp")
    to_date: Optional[datetime] = Field(default=None, description="End timestamp")

    @field_validator("interval")
    @classmethod
    def validate_interval(cls, v: str) -> str:
        allowed = ["1h", "6h", "1d", "1w", "max"]
        if v not in allowed:
            raise ValueError(f"interval must be one of {allowed}")
        return v


class EventCollectSpec(BaseCollectSpec):
    """Specification for fetching event lifecycle data."""

    event_id: Optional[str] = Field(default=None, description="Event ID")
    slug: Optional[str] = Field(default=None, description="Event slug")
    include_markets: bool = Field(
        default=True, description="Include nested market data"
    )
    active: bool = Field(default=True, description="Filter active events")
    limit: int = Field(default=100, ge=1, le=500, description="Page size")
    offset: int = Field(default=0, ge=0, description="Pagination offset")


# --- Result models ---


class Market(BaseModel):
    """A Polymarket prediction market."""

    id: str
    condition_id: str
    question: str
    slug: str
    outcomes: List[str]
    outcome_prices: List[float]
    volume: float
    liquidity: float
    open_interest: Optional[float] = None
    best_bid: Optional[float] = None
    best_ask: Optional[float] = None
    last_trade_price: Optional[float] = None
    start_date: Optional[datetime] = None
    end_date: Optional[datetime] = None
    active: bool
    closed: bool
    clob_token_ids: List[str] = Field(default_factory=list)
    neg_risk: bool = False
    category: Optional[str] = None
    collected_at: datetime = Field(default_factory=datetime.now)

    class Config:
        frozen = False


class OrderBookLevel(BaseModel):
    """A single price level in an orderbook."""

    price: float
    size: float


class OrderBookSnapshot(BaseModel):
    """Full orderbook for a token."""

    token_id: str
    bids: List[OrderBookLevel] = Field(default_factory=list)
    asks: List[OrderBookLevel] = Field(default_factory=list)
    spread: Optional[float] = None
    midpoint: Optional[float] = None
    collected_at: datetime = Field(default_factory=datetime.now)

    class Config:
        frozen = False


class PricePoint(BaseModel):
    """A single price data point in a time series."""

    timestamp: int
    price: float


class PriceSnapshot(BaseModel):
    """Current price for a token."""

    token_id: str
    bid: Optional[float] = None
    ask: Optional[float] = None
    midpoint: Optional[float] = None
    last_trade_price: Optional[float] = None
    collected_at: datetime = Field(default_factory=datetime.now)

    class Config:
        frozen = False


class TradeHistory(BaseModel):
    """Historical price time-series for a token."""

    token_id: str
    interval: str
    history: List[PricePoint] = Field(default_factory=list)
    collected_at: datetime = Field(default_factory=datetime.now)

    class Config:
        frozen = False


class EventInfo(BaseModel):
    """A Polymarket event (group of related markets)."""

    id: str
    title: str
    slug: str
    start_date: Optional[datetime] = None
    end_date: Optional[datetime] = None
    markets: List[Market] = Field(default_factory=list)
    collected_at: datetime = Field(default_factory=datetime.now)

    class Config:
        frozen = False


class PolymarketResult(BaseModel):
    """Wraps any Polymarket response with metadata and status."""

    markets: List[Market] = Field(default_factory=list)
    events: List[EventInfo] = Field(default_factory=list)
    prices: List[PriceSnapshot] = Field(default_factory=list)
    orderbooks: List[OrderBookSnapshot] = Field(default_factory=list)
    trade_history: Optional[TradeHistory] = None
    total_count: int = 0
    collected_at: datetime = Field(default_factory=datetime.now)
    status: str = Field(default="success")
    error: Optional[str] = None

    class Config:
        frozen = False
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd /Users/ziv.a/repos_/collectors/collectors && python -m pytest tests/polymarket/test_models.py -v`
Expected: All PASS

- [ ] **Step 5: Commit**

```bash
cd /Users/ziv.a/repos_/collectors/collectors
git add src/connectors/polymarket/__init__.py src/connectors/polymarket/models.py tests/polymarket/__init__.py tests/polymarket/test_models.py
git commit -m "feat(polymarket): add Pydantic models for config, specs, and results"
```

---

### Task 2: Gamma Client — Market Discovery & Events

**Files:**
- Create: `src/connectors/polymarket/gamma_client.py`
- Test: `tests/polymarket/test_gamma_client.py`

- [ ] **Step 1: Write tests for GammaClient**

Create `tests/polymarket/test_gamma_client.py`:

```python
"""Tests for Polymarket Gamma API client."""

import pytest
from unittest.mock import AsyncMock, patch, MagicMock
import httpx
from connectors.polymarket.models import PolymarketClientConfig
from connectors.polymarket.gamma_client import GammaClient


SAMPLE_MARKET = {
    "id": "12345",
    "conditionId": "cond_abc",
    "question": "Will BTC hit 100k?",
    "slug": "will-btc-hit-100k",
    "outcomes": '["Yes","No"]',
    "outcomePrices": '["0.65","0.35"]',
    "volume": "1234567.89",
    "liquidity": 50000.0,
    "liquidityNum": 50000.0,
    "openInterest": 25000.0,
    "bestBid": 0.64,
    "bestAsk": 0.66,
    "lastTradePrice": 0.65,
    "startDate": "2026-01-01T00:00:00Z",
    "endDate": "2026-12-31T00:00:00Z",
    "active": True,
    "closed": False,
    "clobTokenIds": '["token_yes","token_no"]',
    "negRisk": False,
    "category": "crypto",
}

SAMPLE_EVENT = {
    "id": "evt_123",
    "title": "Bitcoin Price Milestones",
    "slug": "bitcoin-price-milestones",
    "startDate": "2026-01-01T00:00:00Z",
    "endDate": "2026-12-31T00:00:00Z",
    "markets": [SAMPLE_MARKET],
}


def _mock_response(json_data, status_code=200):
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = status_code
    resp.json.return_value = json_data
    resp.text = str(json_data)
    return resp


class TestGammaClientGetMarkets:
    """Test GammaClient.get_markets()."""

    @pytest.mark.asyncio
    async def test_get_markets_basic(self):
        config = PolymarketClientConfig()
        async with GammaClient(config) as client:
            with patch.object(
                client, "_get_client"
            ) as mock_get:
                mock_http = AsyncMock()
                mock_http.get = AsyncMock(return_value=_mock_response([SAMPLE_MARKET]))
                mock_get.return_value = mock_http

                result = await client.get_markets()

        assert len(result) == 1
        assert result[0]["id"] == "12345"

    @pytest.mark.asyncio
    async def test_get_markets_with_params(self):
        config = PolymarketClientConfig()
        async with GammaClient(config) as client:
            with patch.object(client, "_get_client") as mock_get:
                mock_http = AsyncMock()
                mock_http.get = AsyncMock(return_value=_mock_response([]))
                mock_get.return_value = mock_http

                await client.get_markets(
                    active=True, closed=False, limit=50, offset=10, order="volume"
                )

                call_kwargs = mock_http.get.call_args
                params = call_kwargs.kwargs.get("params") or call_kwargs[1].get("params")
                assert params["active"] == "true"
                assert params["closed"] == "false"
                assert params["limit"] == 50
                assert params["offset"] == 10
                assert params["order"] == "volume"

    @pytest.mark.asyncio
    async def test_get_markets_http_error(self):
        config = PolymarketClientConfig()
        async with GammaClient(config) as client:
            with patch.object(client, "_get_client") as mock_get:
                mock_http = AsyncMock()
                mock_http.get = AsyncMock(return_value=_mock_response({"error": "bad"}, 500))
                mock_get.return_value = mock_http

                from connectors.common.exceptions import DataFetchError

                with pytest.raises(DataFetchError):
                    await client.get_markets()


class TestGammaClientSearch:
    """Test GammaClient.search()."""

    @pytest.mark.asyncio
    async def test_search(self):
        config = PolymarketClientConfig()
        async with GammaClient(config) as client:
            with patch.object(client, "_get_client") as mock_get:
                mock_http = AsyncMock()
                mock_http.get = AsyncMock(return_value=_mock_response([SAMPLE_MARKET]))
                mock_get.return_value = mock_http

                result = await client.search("bitcoin")

                call_kwargs = mock_http.get.call_args
                url = call_kwargs.args[0] if call_kwargs.args else ""
                assert "search" in url or "keyword" in str(call_kwargs)


class TestGammaClientGetEvents:
    """Test GammaClient.get_events()."""

    @pytest.mark.asyncio
    async def test_get_events(self):
        config = PolymarketClientConfig()
        async with GammaClient(config) as client:
            with patch.object(client, "_get_client") as mock_get:
                mock_http = AsyncMock()
                mock_http.get = AsyncMock(return_value=_mock_response([SAMPLE_EVENT]))
                mock_get.return_value = mock_http

                result = await client.get_events()

        assert len(result) == 1
        assert result[0]["title"] == "Bitcoin Price Milestones"

    @pytest.mark.asyncio
    async def test_get_event_by_id(self):
        config = PolymarketClientConfig()
        async with GammaClient(config) as client:
            with patch.object(client, "_get_client") as mock_get:
                mock_http = AsyncMock()
                mock_http.get = AsyncMock(return_value=_mock_response(SAMPLE_EVENT))
                mock_get.return_value = mock_http

                result = await client.get_event("evt_123")

        assert result["id"] == "evt_123"


class TestGammaClientContextManager:
    """Test GammaClient lifecycle."""

    @pytest.mark.asyncio
    async def test_context_manager_closes_client(self):
        config = PolymarketClientConfig()
        client = GammaClient(config)
        client._client = AsyncMock()
        client._client.aclose = AsyncMock()

        async with client:
            pass

        client._client.aclose.assert_awaited_once()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd /Users/ziv.a/repos_/collectors/collectors && python -m pytest tests/polymarket/test_gamma_client.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'connectors.polymarket.gamma_client'`

- [ ] **Step 3: Implement GammaClient**

Create `src/connectors/polymarket/gamma_client.py`:

```python
"""Low-level Polymarket Gamma API client for market discovery."""

import json
import logging
from typing import Any, Dict, List, Optional

import httpx

from connectors.common.exceptions import DataFetchError
from connectors.common.http import with_retry
from connectors.polymarket.models import PolymarketClientConfig

logger = logging.getLogger(__name__)


class GammaClient:
    """Low-level client for Polymarket Gamma API.

    Handles market discovery, events, and search.
    API docs: https://docs.polymarket.com
    """

    def __init__(self, config: PolymarketClientConfig):
        self.config = config
        self._base_url = config.gamma_base_url
        self._client: Optional[httpx.AsyncClient] = None

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self.config.timeout,
                headers={"User-Agent": "Connectors/1.0"},
            )
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def __aenter__(self) -> "GammaClient":
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        await self.close()

    @with_retry(max_attempts=3, min_wait=2, max_wait=10)
    async def get_markets(
        self,
        active: Optional[bool] = None,
        closed: Optional[bool] = None,
        limit: int = 100,
        offset: int = 0,
        order: Optional[str] = None,
        ascending: Optional[bool] = None,
        tag_id: Optional[str] = None,
        slug: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Fetch markets with optional filters.

        Returns raw JSON array from Gamma API.
        """
        try:
            client = self._get_client()
            params: Dict[str, Any] = {"limit": limit, "offset": offset}

            if active is not None:
                params["active"] = str(active).lower()
            if closed is not None:
                params["closed"] = str(closed).lower()
            if order:
                params["order"] = order
            if ascending is not None:
                params["ascending"] = str(ascending).lower()
            if tag_id:
                params["tag_id"] = tag_id
            if slug:
                params["slug"] = slug

            logger.debug(f"GET /markets params={params}")
            response = await client.get(f"{self._base_url}/markets", params=params)

            if response.status_code != 200:
                raise DataFetchError(
                    f"Gamma API /markets returned HTTP {response.status_code}"
                )

            return response.json()

        except httpx.HTTPError as e:
            raise DataFetchError(f"HTTP error fetching markets: {e}")
        except DataFetchError:
            raise
        except Exception as e:
            raise DataFetchError(f"Error fetching markets: {e}")

    @with_retry(max_attempts=3, min_wait=2, max_wait=10)
    async def search(self, keyword: str) -> List[Dict[str, Any]]:
        """Search markets by keyword.

        Returns raw JSON array from Gamma API.
        """
        try:
            client = self._get_client()
            params = {"keyword": keyword}

            logger.debug(f"GET /search keyword={keyword}")
            response = await client.get(f"{self._base_url}/search", params=params)

            if response.status_code != 200:
                raise DataFetchError(
                    f"Gamma API /search returned HTTP {response.status_code}"
                )

            return response.json()

        except httpx.HTTPError as e:
            raise DataFetchError(f"HTTP error searching markets: {e}")
        except DataFetchError:
            raise
        except Exception as e:
            raise DataFetchError(f"Error searching markets: {e}")

    @with_retry(max_attempts=3, min_wait=2, max_wait=10)
    async def get_events(
        self,
        active: Optional[bool] = None,
        closed: Optional[bool] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """Fetch events with optional filters.

        Returns raw JSON array of event objects.
        """
        try:
            client = self._get_client()
            params: Dict[str, Any] = {"limit": limit, "offset": offset}

            if active is not None:
                params["active"] = str(active).lower()
            if closed is not None:
                params["closed"] = str(closed).lower()

            logger.debug(f"GET /events params={params}")
            response = await client.get(f"{self._base_url}/events", params=params)

            if response.status_code != 200:
                raise DataFetchError(
                    f"Gamma API /events returned HTTP {response.status_code}"
                )

            return response.json()

        except httpx.HTTPError as e:
            raise DataFetchError(f"HTTP error fetching events: {e}")
        except DataFetchError:
            raise
        except Exception as e:
            raise DataFetchError(f"Error fetching events: {e}")

    @with_retry(max_attempts=3, min_wait=2, max_wait=10)
    async def get_event(self, event_id: str) -> Dict[str, Any]:
        """Fetch a single event by ID.

        Returns raw JSON object.
        """
        try:
            client = self._get_client()

            logger.debug(f"GET /events/{event_id}")
            response = await client.get(f"{self._base_url}/events/{event_id}")

            if response.status_code != 200:
                raise DataFetchError(
                    f"Gamma API /events/{event_id} returned HTTP {response.status_code}"
                )

            return response.json()

        except httpx.HTTPError as e:
            raise DataFetchError(f"HTTP error fetching event {event_id}: {e}")
        except DataFetchError:
            raise
        except Exception as e:
            raise DataFetchError(f"Error fetching event {event_id}: {e}")
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd /Users/ziv.a/repos_/collectors/collectors && python -m pytest tests/polymarket/test_gamma_client.py -v`
Expected: All PASS

- [ ] **Step 5: Commit**

```bash
cd /Users/ziv.a/repos_/collectors/collectors
git add src/connectors/polymarket/gamma_client.py tests/polymarket/test_gamma_client.py
git commit -m "feat(polymarket): add GammaClient for market discovery and events"
```

---

### Task 3: CLOB Client — Prices, Orderbooks, History

**Files:**
- Create: `src/connectors/polymarket/clob_client.py`
- Test: `tests/polymarket/test_clob_client.py`

- [ ] **Step 1: Write tests for CLOBClient**

Create `tests/polymarket/test_clob_client.py`:

```python
"""Tests for Polymarket CLOB API client."""

import pytest
from unittest.mock import AsyncMock, patch, MagicMock
import httpx
from connectors.polymarket.models import PolymarketClientConfig
from connectors.polymarket.clob_client import CLOBClient
from connectors.common.exceptions import DataFetchError


def _mock_response(json_data, status_code=200):
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = status_code
    resp.json.return_value = json_data
    resp.text = str(json_data)
    return resp


class TestCLOBClientGetPrice:
    """Test CLOBClient.get_price()."""

    @pytest.mark.asyncio
    async def test_get_price(self):
        config = PolymarketClientConfig()
        async with CLOBClient(config) as client:
            with patch.object(client, "_get_client") as mock_get:
                mock_http = AsyncMock()
                mock_http.get = AsyncMock(return_value=_mock_response({"price": "0.65"}))
                mock_get.return_value = mock_http

                result = await client.get_price("token_abc", side="BUY")

        assert result == {"price": "0.65"}

    @pytest.mark.asyncio
    async def test_get_price_passes_params(self):
        config = PolymarketClientConfig()
        async with CLOBClient(config) as client:
            with patch.object(client, "_get_client") as mock_get:
                mock_http = AsyncMock()
                mock_http.get = AsyncMock(return_value=_mock_response({"price": "0.65"}))
                mock_get.return_value = mock_http

                await client.get_price("token_abc", side="SELL")

                call_kwargs = mock_http.get.call_args
                params = call_kwargs.kwargs.get("params") or call_kwargs[1].get("params")
                assert params["token_id"] == "token_abc"
                assert params["side"] == "SELL"

    @pytest.mark.asyncio
    async def test_get_price_error(self):
        config = PolymarketClientConfig()
        async with CLOBClient(config) as client:
            with patch.object(client, "_get_client") as mock_get:
                mock_http = AsyncMock()
                mock_http.get = AsyncMock(return_value=_mock_response({}, 500))
                mock_get.return_value = mock_http

                with pytest.raises(DataFetchError):
                    await client.get_price("token_abc")


class TestCLOBClientGetBook:
    """Test CLOBClient.get_book()."""

    @pytest.mark.asyncio
    async def test_get_book(self):
        book_data = {
            "bids": [{"price": "0.64", "size": "1500"}],
            "asks": [{"price": "0.66", "size": "2000"}],
        }
        config = PolymarketClientConfig()
        async with CLOBClient(config) as client:
            with patch.object(client, "_get_client") as mock_get:
                mock_http = AsyncMock()
                mock_http.get = AsyncMock(return_value=_mock_response(book_data))
                mock_get.return_value = mock_http

                result = await client.get_book("token_abc")

        assert len(result["bids"]) == 1
        assert len(result["asks"]) == 1


class TestCLOBClientGetMidpoint:
    """Test CLOBClient.get_midpoint()."""

    @pytest.mark.asyncio
    async def test_get_midpoint(self):
        config = PolymarketClientConfig()
        async with CLOBClient(config) as client:
            with patch.object(client, "_get_client") as mock_get:
                mock_http = AsyncMock()
                mock_http.get = AsyncMock(return_value=_mock_response({"midpoint": "0.65"}))
                mock_get.return_value = mock_http

                result = await client.get_midpoint("token_abc")

        assert result == {"midpoint": "0.65"}


class TestCLOBClientGetPriceHistory:
    """Test CLOBClient.get_price_history()."""

    @pytest.mark.asyncio
    async def test_get_price_history(self):
        history_data = {
            "history": [
                {"t": 1630454400, "p": "0.52"},
                {"t": 1630540800, "p": "0.55"},
            ]
        }
        config = PolymarketClientConfig()
        async with CLOBClient(config) as client:
            with patch.object(client, "_get_client") as mock_get:
                mock_http = AsyncMock()
                mock_http.get = AsyncMock(return_value=_mock_response(history_data))
                mock_get.return_value = mock_http

                result = await client.get_price_history("token_abc", interval="1d")

        assert len(result["history"]) == 2

    @pytest.mark.asyncio
    async def test_get_price_history_with_timestamps(self):
        config = PolymarketClientConfig()
        async with CLOBClient(config) as client:
            with patch.object(client, "_get_client") as mock_get:
                mock_http = AsyncMock()
                mock_http.get = AsyncMock(return_value=_mock_response({"history": []}))
                mock_get.return_value = mock_http

                await client.get_price_history(
                    "token_abc", start_ts=1000000, end_ts=2000000, fidelity=60
                )

                call_kwargs = mock_http.get.call_args
                params = call_kwargs.kwargs.get("params") or call_kwargs[1].get("params")
                assert params["startTs"] == 1000000
                assert params["endTs"] == 2000000
                assert params["fidelity"] == 60


class TestCLOBClientContextManager:
    """Test CLOBClient lifecycle."""

    @pytest.mark.asyncio
    async def test_context_manager(self):
        config = PolymarketClientConfig()
        client = CLOBClient(config)
        client._client = AsyncMock()
        client._client.aclose = AsyncMock()

        async with client:
            pass

        client._client.aclose.assert_awaited_once()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd /Users/ziv.a/repos_/collectors/collectors && python -m pytest tests/polymarket/test_clob_client.py -v`
Expected: FAIL — `ModuleNotFoundError`

- [ ] **Step 3: Implement CLOBClient**

Create `src/connectors/polymarket/clob_client.py`:

```python
"""Low-level Polymarket CLOB API client for pricing and trade data."""

import logging
from typing import Any, Dict, Optional

import httpx

from connectors.common.exceptions import DataFetchError
from connectors.common.http import with_retry
from connectors.polymarket.models import PolymarketClientConfig

logger = logging.getLogger(__name__)


class CLOBClient:
    """Low-level client for Polymarket CLOB API.

    Handles prices, orderbooks, midpoints, and price history.
    All endpoints are read-only and public (no auth needed).
    """

    def __init__(self, config: PolymarketClientConfig):
        self.config = config
        self._base_url = config.clob_base_url
        self._client: Optional[httpx.AsyncClient] = None

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self.config.timeout,
                headers={"User-Agent": "Connectors/1.0"},
            )
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def __aenter__(self) -> "CLOBClient":
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        await self.close()

    @with_retry(max_attempts=3, min_wait=2, max_wait=10)
    async def get_price(
        self, token_id: str, side: str = "BUY"
    ) -> Dict[str, Any]:
        """Get current price for a token.

        Args:
            token_id: CLOB token identifier
            side: BUY (lowest ask) or SELL (highest bid)
        """
        try:
            client = self._get_client()
            params = {"token_id": token_id, "side": side}

            logger.debug(f"GET /price token_id={token_id} side={side}")
            response = await client.get(f"{self._base_url}/price", params=params)

            if response.status_code != 200:
                raise DataFetchError(
                    f"CLOB API /price returned HTTP {response.status_code}"
                )

            return response.json()

        except httpx.HTTPError as e:
            raise DataFetchError(f"HTTP error fetching price: {e}")
        except DataFetchError:
            raise
        except Exception as e:
            raise DataFetchError(f"Error fetching price: {e}")

    @with_retry(max_attempts=3, min_wait=2, max_wait=10)
    async def get_book(self, token_id: str) -> Dict[str, Any]:
        """Get full orderbook for a token."""
        try:
            client = self._get_client()
            params = {"token_id": token_id}

            logger.debug(f"GET /book token_id={token_id}")
            response = await client.get(f"{self._base_url}/book", params=params)

            if response.status_code != 200:
                raise DataFetchError(
                    f"CLOB API /book returned HTTP {response.status_code}"
                )

            return response.json()

        except httpx.HTTPError as e:
            raise DataFetchError(f"HTTP error fetching orderbook: {e}")
        except DataFetchError:
            raise
        except Exception as e:
            raise DataFetchError(f"Error fetching orderbook: {e}")

    @with_retry(max_attempts=3, min_wait=2, max_wait=10)
    async def get_midpoint(self, token_id: str) -> Dict[str, Any]:
        """Get midpoint price for a token."""
        try:
            client = self._get_client()
            params = {"token_id": token_id}

            logger.debug(f"GET /midpoint token_id={token_id}")
            response = await client.get(f"{self._base_url}/midpoint", params=params)

            if response.status_code != 200:
                raise DataFetchError(
                    f"CLOB API /midpoint returned HTTP {response.status_code}"
                )

            return response.json()

        except httpx.HTTPError as e:
            raise DataFetchError(f"HTTP error fetching midpoint: {e}")
        except DataFetchError:
            raise
        except Exception as e:
            raise DataFetchError(f"Error fetching midpoint: {e}")

    @with_retry(max_attempts=3, min_wait=2, max_wait=10)
    async def get_price_history(
        self,
        token_id: str,
        interval: str = "1d",
        start_ts: Optional[int] = None,
        end_ts: Optional[int] = None,
        fidelity: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Get historical price time-series.

        Args:
            token_id: CLOB token identifier
            interval: Time interval (1h, 6h, 1d, 1w, max)
            start_ts: Start unix timestamp (seconds)
            end_ts: End unix timestamp (seconds)
            fidelity: Granularity in minutes (e.g., 60=hourly)
        """
        try:
            client = self._get_client()
            params: Dict[str, Any] = {"market": token_id, "interval": interval}

            if start_ts is not None:
                params["startTs"] = start_ts
            if end_ts is not None:
                params["endTs"] = end_ts
            if fidelity is not None:
                params["fidelity"] = fidelity

            logger.debug(f"GET /prices-history params={params}")
            response = await client.get(
                f"{self._base_url}/prices-history", params=params
            )

            if response.status_code != 200:
                raise DataFetchError(
                    f"CLOB API /prices-history returned HTTP {response.status_code}"
                )

            return response.json()

        except httpx.HTTPError as e:
            raise DataFetchError(f"HTTP error fetching price history: {e}")
        except DataFetchError:
            raise
        except Exception as e:
            raise DataFetchError(f"Error fetching price history: {e}")
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd /Users/ziv.a/repos_/collectors/collectors && python -m pytest tests/polymarket/test_clob_client.py -v`
Expected: All PASS

- [ ] **Step 5: Commit**

```bash
cd /Users/ziv.a/repos_/collectors/collectors
git add src/connectors/polymarket/clob_client.py tests/polymarket/test_clob_client.py
git commit -m "feat(polymarket): add CLOBClient for prices, orderbooks, and history"
```

---

### Task 4: Collector — High-Level Public API

**Files:**
- Create: `src/connectors/polymarket/collector.py`
- Test: `tests/polymarket/test_collector.py`

- [ ] **Step 1: Write tests for PolymarketCollector**

Create `tests/polymarket/test_collector.py`:

```python
"""Tests for Polymarket collector (high-level API)."""

import pytest
from unittest.mock import AsyncMock, patch, MagicMock
from datetime import datetime

from connectors.polymarket.models import (
    PolymarketClientConfig,
    MarketCollectSpec,
    PriceCollectSpec,
    TradeHistorySpec,
    EventCollectSpec,
    Market,
    PriceSnapshot,
    OrderBookSnapshot,
    EventInfo,
)
from connectors.polymarket.collector import PolymarketCollector
from connectors.common.exceptions import DataFetchError


SAMPLE_MARKET_RAW = {
    "id": "12345",
    "conditionId": "cond_abc",
    "question": "Will BTC hit 100k?",
    "slug": "will-btc-hit-100k",
    "outcomes": '["Yes","No"]',
    "outcomePrices": '["0.65","0.35"]',
    "volume": "1234567.89",
    "liquidity": 50000.0,
    "openInterest": 25000.0,
    "bestBid": 0.64,
    "bestAsk": 0.66,
    "lastTradePrice": 0.65,
    "startDate": "2026-01-01T00:00:00Z",
    "endDate": "2026-12-31T00:00:00Z",
    "active": True,
    "closed": False,
    "clobTokenIds": '["token_yes","token_no"]',
    "negRisk": False,
    "category": "crypto",
}


class TestFetchMarkets:
    """Test PolymarketCollector.fetch_markets()."""

    @pytest.mark.asyncio
    async def test_fetch_markets_success(self):
        config = PolymarketClientConfig()
        collector = PolymarketCollector(config)
        spec = MarketCollectSpec(active=True, limit=10)

        with patch(
            "connectors.polymarket.collector.GammaClient"
        ) as MockGamma:
            mock_instance = AsyncMock()
            mock_instance.get_markets = AsyncMock(return_value=[SAMPLE_MARKET_RAW])
            mock_instance.__aenter__ = AsyncMock(return_value=mock_instance)
            mock_instance.__aexit__ = AsyncMock(return_value=None)
            MockGamma.return_value = mock_instance

            result = await collector.fetch_markets(spec)

        assert result.status == "success"
        assert len(result.markets) == 1
        assert result.markets[0].question == "Will BTC hit 100k?"
        assert result.markets[0].outcomes == ["Yes", "No"]
        assert result.markets[0].outcome_prices == [0.65, 0.35]

    @pytest.mark.asyncio
    async def test_fetch_markets_with_search(self):
        config = PolymarketClientConfig()
        collector = PolymarketCollector(config)
        spec = MarketCollectSpec(query="bitcoin")

        with patch(
            "connectors.polymarket.collector.GammaClient"
        ) as MockGamma:
            mock_instance = AsyncMock()
            mock_instance.search = AsyncMock(return_value=[SAMPLE_MARKET_RAW])
            mock_instance.__aenter__ = AsyncMock(return_value=mock_instance)
            mock_instance.__aexit__ = AsyncMock(return_value=None)
            MockGamma.return_value = mock_instance

            result = await collector.fetch_markets(spec)

        assert result.status == "success"
        mock_instance.search.assert_awaited_once_with("bitcoin")

    @pytest.mark.asyncio
    async def test_fetch_markets_error_graceful(self):
        config = PolymarketClientConfig()
        collector = PolymarketCollector(config)
        spec = MarketCollectSpec()

        with patch(
            "connectors.polymarket.collector.GammaClient"
        ) as MockGamma:
            mock_instance = AsyncMock()
            mock_instance.get_markets = AsyncMock(
                side_effect=DataFetchError("connection failed")
            )
            mock_instance.__aenter__ = AsyncMock(return_value=mock_instance)
            mock_instance.__aexit__ = AsyncMock(return_value=None)
            MockGamma.return_value = mock_instance

            result = await collector.fetch_markets(spec)

        assert result.status == "failed"
        assert "connection failed" in result.error


class TestFetchPrices:
    """Test PolymarketCollector.fetch_prices()."""

    @pytest.mark.asyncio
    async def test_fetch_prices_success(self):
        config = PolymarketClientConfig()
        collector = PolymarketCollector(config)
        spec = PriceCollectSpec(token_ids=["token_yes", "token_no"])

        with patch(
            "connectors.polymarket.collector.CLOBClient"
        ) as MockCLOB:
            mock_instance = AsyncMock()
            mock_instance.get_price = AsyncMock(
                side_effect=[{"price": "0.65"}, {"price": "0.35"}]
            )
            mock_instance.get_midpoint = AsyncMock(
                side_effect=[{"midpoint": "0.65"}, {"midpoint": "0.35"}]
            )
            mock_instance.__aenter__ = AsyncMock(return_value=mock_instance)
            mock_instance.__aexit__ = AsyncMock(return_value=None)
            MockCLOB.return_value = mock_instance

            result = await collector.fetch_prices(spec)

        assert result.status == "success"
        assert len(result.prices) == 2
        assert result.prices[0].token_id == "token_yes"

    @pytest.mark.asyncio
    async def test_fetch_prices_with_orderbook(self):
        config = PolymarketClientConfig()
        collector = PolymarketCollector(config)
        spec = PriceCollectSpec(token_ids=["token_yes"], include_orderbook=True)

        book_data = {
            "bids": [{"price": "0.64", "size": "1500"}],
            "asks": [{"price": "0.66", "size": "2000"}],
        }

        with patch(
            "connectors.polymarket.collector.CLOBClient"
        ) as MockCLOB:
            mock_instance = AsyncMock()
            mock_instance.get_price = AsyncMock(return_value={"price": "0.65"})
            mock_instance.get_midpoint = AsyncMock(return_value={"midpoint": "0.65"})
            mock_instance.get_book = AsyncMock(return_value=book_data)
            mock_instance.__aenter__ = AsyncMock(return_value=mock_instance)
            mock_instance.__aexit__ = AsyncMock(return_value=None)
            MockCLOB.return_value = mock_instance

            result = await collector.fetch_prices(spec)

        assert result.status == "success"
        assert len(result.orderbooks) == 1
        assert len(result.orderbooks[0].bids) == 1
        assert result.orderbooks[0].bids[0].price == 0.64

    @pytest.mark.asyncio
    async def test_fetch_prices_partial_failure(self):
        """Individual token failures don't break the whole request."""
        config = PolymarketClientConfig()
        collector = PolymarketCollector(config)
        spec = PriceCollectSpec(token_ids=["good_token", "bad_token"])

        with patch(
            "connectors.polymarket.collector.CLOBClient"
        ) as MockCLOB:
            mock_instance = AsyncMock()
            mock_instance.get_price = AsyncMock(
                side_effect=[{"price": "0.65"}, DataFetchError("not found")]
            )
            mock_instance.get_midpoint = AsyncMock(
                side_effect=[{"midpoint": "0.65"}, DataFetchError("not found")]
            )
            mock_instance.__aenter__ = AsyncMock(return_value=mock_instance)
            mock_instance.__aexit__ = AsyncMock(return_value=None)
            MockCLOB.return_value = mock_instance

            result = await collector.fetch_prices(spec)

        assert result.status == "success"
        assert len(result.prices) == 1


class TestFetchTradeHistory:
    """Test PolymarketCollector.fetch_trade_history()."""

    @pytest.mark.asyncio
    async def test_fetch_trade_history_success(self):
        config = PolymarketClientConfig()
        collector = PolymarketCollector(config)
        spec = TradeHistorySpec(token_id="token_abc", interval="1d")

        history_data = {
            "history": [
                {"t": 1630454400, "p": "0.52"},
                {"t": 1630540800, "p": "0.55"},
            ]
        }

        with patch(
            "connectors.polymarket.collector.CLOBClient"
        ) as MockCLOB:
            mock_instance = AsyncMock()
            mock_instance.get_price_history = AsyncMock(return_value=history_data)
            mock_instance.__aenter__ = AsyncMock(return_value=mock_instance)
            mock_instance.__aexit__ = AsyncMock(return_value=None)
            MockCLOB.return_value = mock_instance

            result = await collector.fetch_trade_history(spec)

        assert result.status == "success"
        assert result.trade_history is not None
        assert len(result.trade_history.history) == 2
        assert result.trade_history.history[0].price == 0.52

    @pytest.mark.asyncio
    async def test_fetch_trade_history_error(self):
        config = PolymarketClientConfig()
        collector = PolymarketCollector(config)
        spec = TradeHistorySpec(token_id="bad_token")

        with patch(
            "connectors.polymarket.collector.CLOBClient"
        ) as MockCLOB:
            mock_instance = AsyncMock()
            mock_instance.get_price_history = AsyncMock(
                side_effect=DataFetchError("not found")
            )
            mock_instance.__aenter__ = AsyncMock(return_value=mock_instance)
            mock_instance.__aexit__ = AsyncMock(return_value=None)
            MockCLOB.return_value = mock_instance

            result = await collector.fetch_trade_history(spec)

        assert result.status == "failed"
        assert "not found" in result.error


class TestFetchEvents:
    """Test PolymarketCollector.fetch_events()."""

    @pytest.mark.asyncio
    async def test_fetch_events_success(self):
        config = PolymarketClientConfig()
        collector = PolymarketCollector(config)
        spec = EventCollectSpec()

        raw_event = {
            "id": "evt_123",
            "title": "Bitcoin Price Milestones",
            "slug": "bitcoin-milestones",
            "startDate": "2026-01-01T00:00:00Z",
            "endDate": "2026-12-31T00:00:00Z",
            "markets": [SAMPLE_MARKET_RAW],
        }

        with patch(
            "connectors.polymarket.collector.GammaClient"
        ) as MockGamma:
            mock_instance = AsyncMock()
            mock_instance.get_events = AsyncMock(return_value=[raw_event])
            mock_instance.__aenter__ = AsyncMock(return_value=mock_instance)
            mock_instance.__aexit__ = AsyncMock(return_value=None)
            MockGamma.return_value = mock_instance

            result = await collector.fetch_events(spec)

        assert result.status == "success"
        assert len(result.events) == 1
        assert result.events[0].title == "Bitcoin Price Milestones"
        assert len(result.events[0].markets) == 1

    @pytest.mark.asyncio
    async def test_fetch_single_event(self):
        config = PolymarketClientConfig()
        collector = PolymarketCollector(config)
        spec = EventCollectSpec(event_id="evt_123")

        raw_event = {
            "id": "evt_123",
            "title": "Bitcoin Milestones",
            "slug": "bitcoin-milestones",
            "markets": [SAMPLE_MARKET_RAW],
        }

        with patch(
            "connectors.polymarket.collector.GammaClient"
        ) as MockGamma:
            mock_instance = AsyncMock()
            mock_instance.get_event = AsyncMock(return_value=raw_event)
            mock_instance.__aenter__ = AsyncMock(return_value=mock_instance)
            mock_instance.__aexit__ = AsyncMock(return_value=None)
            MockGamma.return_value = mock_instance

            result = await collector.fetch_events(spec)

        assert result.status == "success"
        assert len(result.events) == 1
        mock_instance.get_event.assert_awaited_once_with("evt_123")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd /Users/ziv.a/repos_/collectors/collectors && python -m pytest tests/polymarket/test_collector.py -v`
Expected: FAIL — `ModuleNotFoundError`

- [ ] **Step 3: Implement PolymarketCollector**

Create `src/connectors/polymarket/collector.py`:

```python
"""High-level Polymarket data collector."""

import json
import logging
from datetime import datetime
from typing import List, Optional

from connectors.polymarket.gamma_client import GammaClient
from connectors.polymarket.clob_client import CLOBClient
from connectors.polymarket.models import (
    PolymarketClientConfig,
    MarketCollectSpec,
    PriceCollectSpec,
    TradeHistorySpec,
    EventCollectSpec,
    Market,
    OrderBookLevel,
    OrderBookSnapshot,
    PricePoint,
    PriceSnapshot,
    TradeHistory,
    EventInfo,
    PolymarketResult,
)

logger = logging.getLogger(__name__)


def _parse_market(raw: dict) -> Market:
    """Parse a raw Gamma API market dict into a Market model."""
    outcomes_raw = raw.get("outcomes", "[]")
    if isinstance(outcomes_raw, str):
        outcomes = json.loads(outcomes_raw)
    else:
        outcomes = outcomes_raw

    prices_raw = raw.get("outcomePrices", "[]")
    if isinstance(prices_raw, str):
        outcome_prices = [float(p) for p in json.loads(prices_raw)]
    else:
        outcome_prices = [float(p) for p in prices_raw]

    token_ids_raw = raw.get("clobTokenIds", "[]")
    if isinstance(token_ids_raw, str):
        clob_token_ids = json.loads(token_ids_raw)
    else:
        clob_token_ids = token_ids_raw or []

    start_date = None
    if raw.get("startDate"):
        try:
            start_date = datetime.fromisoformat(
                raw["startDate"].replace("Z", "+00:00")
            )
        except (ValueError, TypeError):
            pass

    end_date = None
    if raw.get("endDate"):
        try:
            end_date = datetime.fromisoformat(
                raw["endDate"].replace("Z", "+00:00")
            )
        except (ValueError, TypeError):
            pass

    return Market(
        id=raw["id"],
        condition_id=raw.get("conditionId", ""),
        question=raw.get("question", ""),
        slug=raw.get("slug", ""),
        outcomes=outcomes,
        outcome_prices=outcome_prices,
        volume=float(raw.get("volume", 0)),
        liquidity=float(raw.get("liquidity", 0)),
        open_interest=raw.get("openInterest"),
        best_bid=raw.get("bestBid"),
        best_ask=raw.get("bestAsk"),
        last_trade_price=raw.get("lastTradePrice"),
        start_date=start_date,
        end_date=end_date,
        active=raw.get("active", False),
        closed=raw.get("closed", False),
        clob_token_ids=clob_token_ids,
        neg_risk=raw.get("negRisk", False),
        category=raw.get("category"),
    )


def _parse_event(raw: dict) -> EventInfo:
    """Parse a raw Gamma API event dict into an EventInfo model."""
    start_date = None
    if raw.get("startDate"):
        try:
            start_date = datetime.fromisoformat(
                raw["startDate"].replace("Z", "+00:00")
            )
        except (ValueError, TypeError):
            pass

    end_date = None
    if raw.get("endDate"):
        try:
            end_date = datetime.fromisoformat(
                raw["endDate"].replace("Z", "+00:00")
            )
        except (ValueError, TypeError):
            pass

    markets = []
    for m in raw.get("markets", []):
        try:
            markets.append(_parse_market(m))
        except Exception as e:
            logger.warning(f"Error parsing market in event {raw.get('id')}: {e}")

    return EventInfo(
        id=raw["id"],
        title=raw.get("title", ""),
        slug=raw.get("slug", ""),
        start_date=start_date,
        end_date=end_date,
        markets=markets,
    )


class PolymarketCollector:
    """High-level Polymarket data collector.

    Public API for collecting prediction market data.
    All fetch methods return PolymarketResult with status and error handling.
    """

    def __init__(self, config: PolymarketClientConfig):
        self.config = config

    async def fetch_markets(self, spec: MarketCollectSpec) -> PolymarketResult:
        """Discover and list markets.

        Uses search endpoint if spec.query is set, otherwise lists with filters.
        """
        result = PolymarketResult(collected_at=datetime.now())

        try:
            async with GammaClient(self.config) as client:
                if spec.query:
                    raw_markets = await client.search(spec.query)
                else:
                    raw_markets = await client.get_markets(
                        active=spec.active,
                        closed=spec.closed,
                        limit=spec.limit,
                        offset=spec.offset,
                        order=spec.order,
                        ascending=spec.ascending,
                        tag_id=spec.tag,
                    )

                for raw in raw_markets:
                    try:
                        result.markets.append(_parse_market(raw))
                    except Exception as e:
                        logger.warning(f"Error parsing market {raw.get('id', '?')}: {e}")

                result.total_count = len(result.markets)
                result.status = "success"
                logger.info(f"Fetched {result.total_count} markets")

        except Exception as e:
            logger.error(f"Error fetching markets: {e}")
            result.status = "failed"
            result.error = str(e)

        return result

    async def fetch_prices(self, spec: PriceCollectSpec) -> PolymarketResult:
        """Fetch current prices (and optionally orderbooks) for tokens."""
        result = PolymarketResult(collected_at=datetime.now())

        try:
            async with CLOBClient(self.config) as client:
                for token_id in spec.token_ids:
                    try:
                        price_data = await client.get_price(token_id)
                        midpoint_data = await client.get_midpoint(token_id)

                        snapshot = PriceSnapshot(
                            token_id=token_id,
                            ask=float(price_data.get("price", 0)),
                            midpoint=float(midpoint_data.get("midpoint", 0)),
                        )
                        result.prices.append(snapshot)

                        if spec.include_orderbook:
                            book_data = await client.get_book(token_id)
                            orderbook = OrderBookSnapshot(
                                token_id=token_id,
                                bids=[
                                    OrderBookLevel(
                                        price=float(b["price"]), size=float(b["size"])
                                    )
                                    for b in book_data.get("bids", [])
                                ],
                                asks=[
                                    OrderBookLevel(
                                        price=float(a["price"]), size=float(a["size"])
                                    )
                                    for a in book_data.get("asks", [])
                                ],
                            )
                            result.orderbooks.append(orderbook)

                    except Exception as e:
                        logger.warning(
                            f"Error fetching price for token {token_id}: {e}"
                        )

                result.total_count = len(result.prices)
                result.status = "success"
                logger.info(f"Fetched prices for {result.total_count} tokens")

        except Exception as e:
            logger.error(f"Error fetching prices: {e}")
            result.status = "failed"
            result.error = str(e)

        return result

    async def fetch_trade_history(
        self, spec: TradeHistorySpec
    ) -> PolymarketResult:
        """Fetch historical price time-series for a token."""
        result = PolymarketResult(collected_at=datetime.now())

        try:
            async with CLOBClient(self.config) as client:
                start_ts = (
                    int(spec.from_date.timestamp()) if spec.from_date else None
                )
                end_ts = int(spec.to_date.timestamp()) if spec.to_date else None

                raw = await client.get_price_history(
                    token_id=spec.token_id,
                    interval=spec.interval,
                    start_ts=start_ts,
                    end_ts=end_ts,
                    fidelity=spec.fidelity,
                )

                history_points = [
                    PricePoint(timestamp=point["t"], price=float(point["p"]))
                    for point in raw.get("history", [])
                ]

                result.trade_history = TradeHistory(
                    token_id=spec.token_id,
                    interval=spec.interval,
                    history=history_points,
                )
                result.total_count = len(history_points)
                result.status = "success"
                logger.info(
                    f"Fetched {result.total_count} price points for {spec.token_id}"
                )

        except Exception as e:
            logger.error(f"Error fetching trade history: {e}")
            result.status = "failed"
            result.error = str(e)

        return result

    async def fetch_events(self, spec: EventCollectSpec) -> PolymarketResult:
        """Fetch events (groups of related markets)."""
        result = PolymarketResult(collected_at=datetime.now())

        try:
            async with GammaClient(self.config) as client:
                if spec.event_id:
                    raw_event = await client.get_event(spec.event_id)
                    result.events.append(_parse_event(raw_event))
                elif spec.slug:
                    raw_event = await client.get_event(spec.slug)
                    result.events.append(_parse_event(raw_event))
                else:
                    raw_events = await client.get_events(
                        active=spec.active,
                        closed=not spec.active,
                        limit=spec.limit,
                        offset=spec.offset,
                    )
                    for raw in raw_events:
                        try:
                            result.events.append(_parse_event(raw))
                        except Exception as e:
                            logger.warning(
                                f"Error parsing event {raw.get('id', '?')}: {e}"
                            )

                result.total_count = len(result.events)
                result.status = "success"
                logger.info(f"Fetched {result.total_count} events")

        except Exception as e:
            logger.error(f"Error fetching events: {e}")
            result.status = "failed"
            result.error = str(e)

        return result
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd /Users/ziv.a/repos_/collectors/collectors && python -m pytest tests/polymarket/test_collector.py -v`
Expected: All PASS

- [ ] **Step 5: Commit**

```bash
cd /Users/ziv.a/repos_/collectors/collectors
git add src/connectors/polymarket/collector.py tests/polymarket/test_collector.py
git commit -m "feat(polymarket): add PolymarketCollector with markets, prices, history, events"
```

---

### Task 5: Package Exports and pyproject.toml Update

**Files:**
- Modify: `src/connectors/polymarket/__init__.py`
- Modify: `pyproject.toml`

- [ ] **Step 1: Update polymarket __init__.py with public exports**

Write `src/connectors/polymarket/__init__.py`:

```python
"""Polymarket prediction market data connector."""

from connectors.polymarket.collector import PolymarketCollector
from connectors.polymarket.models import (
    PolymarketClientConfig,
    MarketCollectSpec,
    PriceCollectSpec,
    TradeHistorySpec,
    EventCollectSpec,
    Market,
    OrderBookLevel,
    OrderBookSnapshot,
    PricePoint,
    PriceSnapshot,
    TradeHistory,
    EventInfo,
    PolymarketResult,
)

__all__ = [
    "PolymarketCollector",
    "PolymarketClientConfig",
    "MarketCollectSpec",
    "PriceCollectSpec",
    "TradeHistorySpec",
    "EventCollectSpec",
    "Market",
    "OrderBookLevel",
    "OrderBookSnapshot",
    "PricePoint",
    "PriceSnapshot",
    "TradeHistory",
    "EventInfo",
    "PolymarketResult",
]
```

- [ ] **Step 2: Update pyproject.toml**

Add to `[project.optional-dependencies]`:

```toml
polymarket = [
    # httpx already in core dependencies
]
```

Update the `description` and `keywords` to include `polymarket` and `prediction-markets`.

- [ ] **Step 3: Verify imports work**

Run: `cd /Users/ziv.a/repos_/collectors/collectors && python -c "from connectors.polymarket import PolymarketCollector, PolymarketClientConfig, MarketCollectSpec; print('OK')"`
Expected: `OK`

- [ ] **Step 4: Run full test suite**

Run: `cd /Users/ziv.a/repos_/collectors/collectors && python -m pytest tests/polymarket/ -v`
Expected: All PASS

- [ ] **Step 5: Commit**

```bash
cd /Users/ziv.a/repos_/collectors/collectors
git add src/connectors/polymarket/__init__.py pyproject.toml
git commit -m "feat(polymarket): add package exports and pyproject.toml entry"
```

---

### Task 6: Example Script

**Files:**
- Create: `examples/polymarket_example.py`

- [ ] **Step 1: Create example script**

Create `examples/polymarket_example.py`:

```python
"""Polymarket connector example.

Shows how to discover markets, fetch prices, history, and events.
No API key needed — all endpoints are public.
"""

import asyncio
import sys
from connectors import setup_logging
from connectors.polymarket import (
    PolymarketCollector,
    PolymarketClientConfig,
    MarketCollectSpec,
    PriceCollectSpec,
    TradeHistorySpec,
    EventCollectSpec,
)


async def main():
    setup_logging(level="INFO")

    config = PolymarketClientConfig(timeout=30)
    collector = PolymarketCollector(config)

    # 1. Discover active markets sorted by volume
    print("=" * 60)
    print("DISCOVERING TOP MARKETS BY VOLUME")
    print("=" * 60)

    spec = MarketCollectSpec(active=True, order="volume", ascending=False, limit=5)
    result = await collector.fetch_markets(spec)

    if result.status == "success":
        for i, market in enumerate(result.markets, 1):
            prices_str = " / ".join(
                f"{o}: {p:.0%}"
                for o, p in zip(market.outcomes, market.outcome_prices)
            )
            print(f"\n{i}. {market.question}")
            print(f"   Prices: {prices_str}")
            print(f"   Volume: ${market.volume:,.0f} | Liquidity: ${market.liquidity:,.0f}")
            print(f"   Active: {market.active} | Token IDs: {market.clob_token_ids[:2]}")
    else:
        print(f"Failed: {result.error}")

    # 2. Fetch prices for the first market's tokens
    if result.markets and result.markets[0].clob_token_ids:
        token_ids = result.markets[0].clob_token_ids[:2]
        print(f"\n{'=' * 60}")
        print(f"FETCHING PRICES + ORDERBOOK FOR: {result.markets[0].question[:50]}")
        print(f"{'=' * 60}")

        price_spec = PriceCollectSpec(token_ids=token_ids, include_orderbook=True)
        price_result = await collector.fetch_prices(price_spec)

        if price_result.status == "success":
            for snap in price_result.prices:
                print(f"\n  Token: {snap.token_id[:16]}...")
                print(f"  Ask: {snap.ask} | Midpoint: {snap.midpoint}")

            for book in price_result.orderbooks:
                print(f"\n  Orderbook ({book.token_id[:16]}...):")
                for bid in book.bids[:3]:
                    print(f"    BID {bid.price:.4f} x {bid.size:.0f}")
                for ask in book.asks[:3]:
                    print(f"    ASK {ask.price:.4f} x {ask.size:.0f}")

        # 3. Fetch price history
        print(f"\n{'=' * 60}")
        print("PRICE HISTORY (1d interval)")
        print(f"{'=' * 60}")

        history_spec = TradeHistorySpec(token_id=token_ids[0], interval="1d")
        history_result = await collector.fetch_trade_history(history_spec)

        if history_result.status == "success" and history_result.trade_history:
            points = history_result.trade_history.history
            print(f"  {len(points)} data points")
            for point in points[-5:]:
                print(f"  ts={point.timestamp} price={point.price:.4f}")

    # 4. Fetch events
    print(f"\n{'=' * 60}")
    print("RECENT EVENTS")
    print(f"{'=' * 60}")

    event_spec = EventCollectSpec(active=True, limit=3)
    event_result = await collector.fetch_events(event_spec)

    if event_result.status == "success":
        for evt in event_result.events:
            print(f"\n  {evt.title}")
            print(f"  Slug: {evt.slug} | Markets: {len(evt.markets)}")


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(main())
```

- [ ] **Step 2: Commit**

```bash
cd /Users/ziv.a/repos_/collectors/collectors
git add examples/polymarket_example.py
git commit -m "feat(polymarket): add example script"
```

---

### Task 7: Integration Tests (Real API)

**Files:**
- Create: `tests/polymarket/test_integration.py`

- [ ] **Step 1: Create integration tests**

Create `tests/polymarket/test_integration.py`:

```python
"""Integration tests for Polymarket connector (hits real API).

These tests require network access. They use public endpoints (no auth).
Skip with: pytest -m "not integration"
"""

import pytest
from datetime import datetime

from connectors.polymarket import (
    PolymarketCollector,
    PolymarketClientConfig,
    MarketCollectSpec,
    PriceCollectSpec,
    TradeHistorySpec,
    EventCollectSpec,
    Market,
    EventInfo,
)


pytestmark = pytest.mark.integration


@pytest.fixture
def config():
    return PolymarketClientConfig(timeout=15)


@pytest.fixture
def collector(config):
    return PolymarketCollector(config)


@pytest.mark.asyncio
class TestMarketDiscovery:
    """Integration tests for market discovery."""

    async def test_fetch_active_markets(self, collector):
        spec = MarketCollectSpec(active=True, limit=5)
        result = await collector.fetch_markets(spec)

        assert result.status == "success"
        assert len(result.markets) > 0
        for market in result.markets:
            assert isinstance(market, Market)
            assert market.question
            assert market.id
            assert len(market.outcomes) >= 2

    async def test_fetch_markets_sorted_by_volume(self, collector):
        spec = MarketCollectSpec(active=True, order="volume", ascending=False, limit=3)
        result = await collector.fetch_markets(spec)

        assert result.status == "success"
        assert len(result.markets) > 0
        if len(result.markets) >= 2:
            assert result.markets[0].volume >= result.markets[1].volume

    async def test_search_markets(self, collector):
        spec = MarketCollectSpec(query="president")
        result = await collector.fetch_markets(spec)

        assert result.status == "success"


@pytest.mark.asyncio
class TestPricing:
    """Integration tests for pricing data."""

    async def test_fetch_prices(self, collector):
        # First get a market to find token IDs
        market_spec = MarketCollectSpec(active=True, order="volume", limit=1)
        market_result = await collector.fetch_markets(market_spec)

        assert market_result.status == "success"
        assert len(market_result.markets) > 0

        token_ids = market_result.markets[0].clob_token_ids
        if not token_ids:
            pytest.skip("No CLOB token IDs found on market")

        price_spec = PriceCollectSpec(token_ids=token_ids[:1])
        result = await collector.fetch_prices(price_spec)

        assert result.status == "success"
        assert len(result.prices) > 0

    async def test_fetch_orderbook(self, collector):
        market_spec = MarketCollectSpec(active=True, order="liquidity", limit=1)
        market_result = await collector.fetch_markets(market_spec)

        if not market_result.markets or not market_result.markets[0].clob_token_ids:
            pytest.skip("No market with CLOB tokens found")

        token_id = market_result.markets[0].clob_token_ids[0]
        price_spec = PriceCollectSpec(token_ids=[token_id], include_orderbook=True)
        result = await collector.fetch_prices(price_spec)

        assert result.status == "success"
        assert len(result.orderbooks) > 0


@pytest.mark.asyncio
class TestTradeHistory:
    """Integration tests for price history."""

    async def test_fetch_price_history(self, collector):
        market_spec = MarketCollectSpec(active=True, order="volume", limit=1)
        market_result = await collector.fetch_markets(market_spec)

        if not market_result.markets or not market_result.markets[0].clob_token_ids:
            pytest.skip("No market with CLOB tokens found")

        token_id = market_result.markets[0].clob_token_ids[0]
        spec = TradeHistorySpec(token_id=token_id, interval="1d")
        result = await collector.fetch_trade_history(spec)

        assert result.status == "success"
        assert result.trade_history is not None


@pytest.mark.asyncio
class TestEvents:
    """Integration tests for events."""

    async def test_fetch_events(self, collector):
        spec = EventCollectSpec(active=True, limit=3)
        result = await collector.fetch_events(spec)

        assert result.status == "success"
        assert len(result.events) > 0
        for event in result.events:
            assert isinstance(event, EventInfo)
            assert event.title
            assert event.id
```

- [ ] **Step 2: Run unit tests (should still pass)**

Run: `cd /Users/ziv.a/repos_/collectors/collectors && python -m pytest tests/polymarket/ -v --ignore=tests/polymarket/test_integration.py`
Expected: All PASS

- [ ] **Step 3: Run integration tests (requires network)**

Run: `cd /Users/ziv.a/repos_/collectors/collectors && python -m pytest tests/polymarket/test_integration.py -v`
Expected: All PASS (public API, no auth needed)

- [ ] **Step 4: Commit**

```bash
cd /Users/ziv.a/repos_/collectors/collectors
git add tests/polymarket/test_integration.py
git commit -m "test(polymarket): add integration tests against real API"
```
