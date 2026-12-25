"""Low-level GNews API client."""

from typing import Dict, Any, Optional
from datetime import datetime
import logging
import httpx

from connectors.gnews.models import GNewsClientConfig
from connectors.common.exceptions import AuthFailed, BadData, RateLimited
from connectors.common.source_client import RetryPolicy, SourceClient

logger = logging.getLogger(__name__)

SOURCE = "gnews"


def _build_http(config: GNewsClientConfig, **overrides: Any) -> SourceClient:
    """The connector's SourceClient. `overrides` are for test doubles."""
    settings: Dict[str, Any] = {
        "headers": {"User-Agent": "Connectors/1.0"},
        "timeout": config.timeout,
        "retry": RetryPolicy(max_attempts=3, base_delay=2.0, max_delay=10.0),
        "secrets": [config.api_key],
    }
    return SourceClient(SOURCE, **{**settings, **overrides})


# GNews answers 403 when the daily quota is used up: retrying cannot help, so the
# wait is long enough to give up at once and cool the source down.
QUOTA_RETRY_AFTER = 3600.0


def _check_key(response: httpx.Response) -> None:
    if response.status_code == 401:
        raise AuthFailed("Invalid GNews API key", source=SOURCE, status=401)
    if response.status_code == 403:
        raise RateLimited(
            "GNews daily quota used up", source=SOURCE, status=403,
            retry_after=QUOTA_RETRY_AFTER,
        )


def _payload(data: Any) -> Dict[str, Any]:
    if not isinstance(data, dict):
        raise BadData("GNews API error: unexpected payload", source=SOURCE)
    if "errors" in data:
        raise BadData(f"GNews API error: {data['errors']}", source=SOURCE)
    len(data.get("articles", []))  # a non-list here is BadData too
    return data


class GNewsClient:
    """Low-level GNews API client.

    Wraps GNews API HTTP endpoints with async support.
    API Documentation: https://gnews.io/docs/v4
    """

    BASE_URL = "https://gnews.io/api/v4"

    def __init__(
        self, config: GNewsClientConfig, *, http: Optional[SourceClient] = None
    ):
        """Initialize GNews API client.

        Args:
            config: GNews client configuration
            http: SourceClient to use instead of building one
        """
        self.config = config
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

    async def __aenter__(self) -> "GNewsClient":
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        await self.close()

    async def search(
        self,
        q: str,
        lang: Optional[str] = None,
        country: Optional[str] = None,
        category: Optional[str] = None,
        from_date: Optional[datetime] = None,
        to_date: Optional[datetime] = None,
        sortby: str = "publishedAt",
        max_results: int = 10,
    ) -> Dict[str, Any]:
        """Search for news articles.

        SourceClient retries outages and rate limits (3 attempts); auth errors
        are not retried.

        Args:
            q: Search query
            lang: Language code (e.g., 'en', 'es', 'fr')
            country: Country code (e.g., 'us', 'gb', 'ca')
            category: News category
            from_date: Start date
            to_date: End date
            sortby: Sort order (publishedAt or relevance)
            max_results: Maximum articles to return (max 100)

        Returns:
            Dict with 'totalArticles' and 'articles' keys

        Raises:
            AuthFailed: If the API key is invalid
            RateLimited: On 429, or 403 (daily quota reached)
            SourceDown, BadData: If the request or its payload is unusable
        """
        # Build query parameters
        params: Dict[str, Any] = {
            "apikey": self.config.api_key,
            "q": q,
            "max": min(max_results, 100),  # GNews max is 100
            "sortby": sortby,
        }

        if lang:
            params["lang"] = lang
        if country:
            params["country"] = country
        if category:
            params["topic"] = category  # GNews uses 'topic' parameter
        if from_date:
            params["from"] = from_date.strftime("%Y-%m-%dT%H:%M:%SZ")
        if to_date:
            params["to"] = to_date.strftime("%Y-%m-%dT%H:%M:%SZ")

        data = await self._get_http().get_parsed(
            f"{self.BASE_URL}/search",
            _payload,
            params=params,
            pass_statuses=(401, 403),
            validate=_check_key,
        )

        logger.info(
            f"Fetched {len(data.get('articles', []))} articles for query '{q}' "
            f"(total available: {data.get('totalArticles', 0)})"
        )
        return data
