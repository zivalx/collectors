"""Low-level Polymarket CLOB API client for pricing and trade data."""

import logging
from typing import Any, Dict, Optional

from connectors.common.source_client import SourceClient
from connectors.polymarket.gamma_client import _build_http, _object
from connectors.polymarket.models import PolymarketClientConfig

logger = logging.getLogger(__name__)


class CLOBClient:
    """Low-level client for Polymarket CLOB API.

    Handles prices, orderbooks, midpoints, and price history.
    All endpoints are read-only and public (no auth needed).
    """

    def __init__(
        self, config: PolymarketClientConfig, *, http: Optional[SourceClient] = None
    ):
        self.config = config
        self._base_url = config.clob_base_url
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

    async def __aenter__(self) -> "CLOBClient":
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        await self.close()

    async def get_price(self, token_id: str, side: str = "BUY") -> Dict[str, Any]:
        """Get current price for a token."""
        logger.debug(f"GET /price token_id={token_id} side={side}")
        return await self._get_http().get_parsed(
            f"{self._base_url}/price",
            _object,
            params={"token_id": token_id, "side": side},
        )

    async def get_book(self, token_id: str) -> Dict[str, Any]:
        """Get full orderbook for a token."""
        logger.debug(f"GET /book token_id={token_id}")
        return await self._get_http().get_parsed(
            f"{self._base_url}/book", _object, params={"token_id": token_id}
        )

    async def get_midpoint(self, token_id: str) -> Dict[str, Any]:
        """Get midpoint price for a token."""
        logger.debug(f"GET /midpoint token_id={token_id}")
        return await self._get_http().get_parsed(
            f"{self._base_url}/midpoint", _object, params={"token_id": token_id}
        )

    async def get_price_history(
        self,
        token_id: str,
        interval: str = "1d",
        start_ts: Optional[int] = None,
        end_ts: Optional[int] = None,
        fidelity: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Get historical price time-series."""
        params: Dict[str, Any] = {"market": token_id, "interval": interval}
        if start_ts is not None:
            params["startTs"] = start_ts
        if end_ts is not None:
            params["endTs"] = end_ts
        if fidelity is not None:
            params["fidelity"] = fidelity
        logger.debug(f"GET /prices-history params={params}")
        return await self._get_http().get_parsed(
            f"{self._base_url}/prices-history", _object, params=params
        )
