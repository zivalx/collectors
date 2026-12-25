"""Low-level Twitter API v2 client."""

import httpx
from typing import Dict, Any, Optional
from datetime import datetime
import logging

from connectors.twitter.models import TwitterClientConfig
from connectors.common.exceptions import AuthFailed, BadData
from connectors.common.source_client import RetryPolicy, SourceClient

logger = logging.getLogger(__name__)

SOURCE = "twitter"


def _build_http(config: TwitterClientConfig, **overrides: Any) -> SourceClient:
    """The connector's SourceClient. `overrides` are for test doubles."""
    settings: Dict[str, Any] = {
        "headers": {"Authorization": f"Bearer {config.bearer_token}"},
        "timeout": config.timeout,
        "retry": RetryPolicy(max_attempts=3, base_delay=1.0, max_delay=10.0),
        "secrets": [config.bearer_token],
    }
    return SourceClient(SOURCE, **{**settings, **overrides})


def _check_token(response: httpx.Response) -> None:
    if response.status_code == 401:
        raise AuthFailed("Invalid Twitter bearer token", source=SOURCE, status=401)


def _payload(data: Any) -> Dict[str, Any]:
    if not isinstance(data, dict):
        raise BadData("Twitter API error: unexpected payload", source=SOURCE)
    if "errors" in data:
        raise BadData(f"Twitter API error: {data['errors']}", source=SOURCE)
    len(data.get("data", []))  # a non-list here is BadData too
    return data


class TwitterClient:
    """Low-level Twitter API v2 client using httpx.

    Enhanced from trender/app/services/twitter_collector.py lines 14-20.
    """

    BASE_URL = "https://api.twitter.com/2"

    def __init__(
        self, config: TwitterClientConfig, *, http: Optional[SourceClient] = None
    ):
        """Initialize Twitter client.

        Args:
            config: Twitter client configuration with bearer token
            http: SourceClient to use instead of building one
        """
        self.config = config
        self._owns_http = http is None
        self._http = _build_http(config) if http is None else http

    async def __aenter__(self):
        """Async context manager entry."""
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Async context manager exit - close the HTTP client we built."""
        if self._owns_http:
            await self._http.aclose()
        logger.info("Twitter client closed")

    async def search_recent(
        self,
        query: str,
        max_results: int = 10,
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Search recent tweets using Twitter API v2.

        Enhanced from trender/app/services/twitter_collector.py lines 14-20.

        Args:
            query: Twitter search query
            max_results: Max tweets to return (10-100)
            start_time: Start time for search (UTC)
            end_time: End time for search (UTC)

        Returns:
            Raw API response JSON

        Raises:
            AuthFailed: Invalid bearer token
            RateLimited: Rate limit exceeded
            SourceDown, BadData, Blocked: Other API errors
        """
        url = f"{self.BASE_URL}/tweets/search/recent"
        params = {
            "query": query,
            "max_results": max_results,
            "tweet.fields": "created_at,author_id,public_metrics",
        }

        if start_time:
            params["start_time"] = start_time.isoformat().replace("+00:00", "Z")
        if end_time:
            params["end_time"] = end_time.isoformat().replace("+00:00", "Z")

        logger.info(f"Searching Twitter for: {query}")
        data = await self._http.get_parsed(
            url,
            _payload,
            params=params,
            pass_statuses=(401,),
            validate=_check_token,
        )
        logger.info(f"Found {len(data.get('data', []))} tweets for query: {query}")
        return data
