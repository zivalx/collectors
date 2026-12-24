"""Arctic Shift, a public archive of Reddit posts and comments.

It needs no credentials and asks for patience: one request every eight seconds, and
a 422 "Timeout. Maybe slow down a bit" in bursts.
"""

from collections.abc import AsyncIterator
from datetime import date, datetime, timedelta, timezone
from typing import Any

from pydantic import Field

from connectors.arctic_shift.models import ArchivePost
from connectors.common.config import BaseClientConfig
from connectors.common.exceptions import RateLimited
from connectors.common.source_client import RetryPolicy, SourceClient

SOURCE = "arctic_shift"
API_ROOT = "https://arctic-shift.photon-reddit.com/api"
PAGE_SIZE = 100


class ArcticShiftConfig(BaseClientConfig):
    """HTTP settings for the archive. Comment trees are slow, so they wait longer."""

    user_agent: str = Field(default="connectors/0.2 (arctic-shift reader)")
    requests_per_second: float = Field(default=0.125, gt=0)
    timeout: int = Field(default=120, description="Request timeout in seconds")
    comments_timeout: int = Field(default=300, description="Comment tree timeout in seconds")


def _build_http(config: ArcticShiftConfig, **overrides: Any) -> SourceClient:
    """The connector's SourceClient. `overrides` are for test doubles."""
    settings: dict[str, Any] = {
        "headers": {"User-Agent": config.user_agent},
        "timeout": config.timeout,
        "per_second": config.requests_per_second,
        "retry": RetryPolicy(max_attempts=6, base_delay=15.0, max_delay=300.0),
        "status_map": {422: RateLimited},
    }
    return SourceClient(SOURCE, **{**settings, **overrides})


def _epoch(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp())


def _parse_posts(data: Any) -> list[ArchivePost]:
    posts = data["data"]
    if not isinstance(posts, list):
        raise TypeError("data is not a list")
    return [ArchivePost(id=p["id"], created_utc=p["created_utc"], raw=p) for p in posts]


def _parse_tree(data: Any) -> dict:
    if not isinstance(data, dict):
        raise TypeError("comment tree is not an object")
    return data


class ArcticShiftClient:
    """The archive through the source guard. Errors are `SourceError`s."""

    def __init__(
        self, config: ArcticShiftConfig | None = None, *, http: SourceClient | None = None
    ):
        self.config = config or ArcticShiftConfig()
        self._owns_http = http is None
        self._http = _build_http(self.config) if http is None else http

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    async def __aenter__(self) -> "ArcticShiftClient":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def search_posts(
        self,
        subreddit: str,
        *,
        after: int,
        before: int,
        limit: int = PAGE_SIZE,
        sort: str = "asc",
    ) -> list[ArchivePost]:
        """One page of the posts created between `after` and `before` (epoch seconds)."""
        return await self._http.get_parsed(
            f"{API_ROOT}/posts/search",
            _parse_posts,
            params={
                "subreddit": subreddit,
                "after": after,
                "before": before,
                "sort": sort,
                "limit": limit,
            },
        )

    async def iter_posts(
        self, subreddit: str, start: date, end: date, *, window_days: int = 7
    ) -> AsyncIterator[ArchivePost]:
        """Every post from `start` up to `end` (exclusive), each id once, oldest first.

        The range is walked in windows of `window_days`. A full page is followed
        from one second before its newest post, while that brings new ids.
        """
        if window_days < 1:
            raise ValueError(f"window_days must be at least 1, got {window_days}")
        seen: set[str] = set()
        day = start
        while day < end:
            next_day = min(day + timedelta(days=window_days), end)
            after, before = _epoch(day), _epoch(next_day)
            day = next_day
            while True:
                page = await self.search_posts(subreddit, after=after, before=before)
                found_new = False
                for post in page:
                    if post.id not in seen:
                        seen.add(post.id)
                        found_new = True
                        yield post
                if len(page) < PAGE_SIZE or not found_new:
                    break
                after = int(max(post.created_utc for post in page)) - 1

    async def comment_tree(self, post_id: str, *, limit: int = 9999) -> dict:
        """The post's full comment tree, exactly as the archive returned it."""
        return await self._http.get_parsed(
            f"{API_ROOT}/comments/tree",
            _parse_tree,
            params={"link_id": f"t3_{post_id}", "limit": limit},
            timeout=self.config.comments_timeout,
        )
