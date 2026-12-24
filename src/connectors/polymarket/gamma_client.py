"""Low-level Polymarket Gamma API client for market discovery."""

import logging
from typing import Any, Dict, List, Optional

from connectors.common.exceptions import BadData
from connectors.common.source_client import RetryPolicy, SourceClient
from connectors.polymarket.models import PolymarketClientConfig

logger = logging.getLogger(__name__)

SOURCE = "polymarket"


def _build_http(config: PolymarketClientConfig, **overrides: Any) -> SourceClient:
    """The SourceClient of both Polymarket APIs. `overrides` are for test doubles."""
    settings: Dict[str, Any] = {
        "headers": {"User-Agent": "Connectors/1.0"},
        "timeout": config.timeout,
        "retry": RetryPolicy(max_attempts=3, base_delay=2.0, max_delay=10.0),
    }
    return SourceClient(SOURCE, **{**settings, **overrides})


def _object(data: Any) -> Dict[str, Any]:
    if not isinstance(data, dict) or "errors" in data:
        raise BadData(f"{SOURCE}: expected an object without errors", source=SOURCE)
    return data


def _rows(data: Any) -> List[Dict[str, Any]]:
    if not isinstance(data, list):
        raise BadData(f"{SOURCE}: expected a list", source=SOURCE)
    return data


def _search_body(data: Any) -> Any:
    return data if isinstance(data, list) else _object(data)


class GammaClient:
    """Low-level client for Polymarket Gamma API.

    Handles market discovery, events, and search.
    API docs: https://docs.polymarket.com
    """

    def __init__(
        self, config: PolymarketClientConfig, *, http: Optional[SourceClient] = None
    ):
        self.config = config
        self._base_url = config.gamma_base_url
        self._http = http
        self._owns_http = http is None

    def _get_http(self) -> SourceClient:
        if self._http is None:
            self._http = _build_http(self.config)
        return self._http

    async def close(self) -> None:
        """Close the HTTP client, unless the caller supplied it."""
        if self._owns_http and self._http is not None:
            await self._http.aclose()
            self._http = None

    async def __aenter__(self) -> "GammaClient":
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        await self.close()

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
        """Fetch markets with optional filters."""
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
        return await self._get_http().get_parsed(
            f"{self._base_url}/markets", _rows, params=params
        )

    async def search(self, keyword: str) -> List[Dict[str, Any]]:
        """Search markets by keyword."""
        logger.debug(f"GET /search keyword={keyword}")
        return await self._get_http().get_parsed(
            f"{self._base_url}/search", _search_body, params={"keyword": keyword}
        )

    async def get_events(
        self,
        active: Optional[bool] = None,
        closed: Optional[bool] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """Fetch events with optional filters."""
        params: Dict[str, Any] = {"limit": limit, "offset": offset}
        if active is not None:
            params["active"] = str(active).lower()
        if closed is not None:
            params["closed"] = str(closed).lower()
        logger.debug(f"GET /events params={params}")
        return await self._get_http().get_parsed(
            f"{self._base_url}/events", _rows, params=params
        )

    async def get_event(self, event_id: str) -> Dict[str, Any]:
        """Fetch a single event by ID."""
        logger.debug(f"GET /events/{event_id}")
        return await self._get_http().get_parsed(
            f"{self._base_url}/events/{event_id}", _object
        )
