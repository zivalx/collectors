"""Arctic Shift, a public archive of Reddit posts and comments.

It needs no credentials and asks for patience: one request every eight seconds, and
a 422 "Timeout. Maybe slow down a bit" in bursts.
"""

import logging
from collections.abc import AsyncIterator
from datetime import date, datetime, timedelta, timezone
from typing import Any

from pydantic import Field

from connectors.arctic_shift.models import ArchivePost
from connectors.common.config import BaseClientConfig
from connectors.common.exceptions import BadData, RateLimited
from connectors.common.source_client import RetryPolicy, SourceClient

logger = logging.getLogger(__name__)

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
        # The archive asks for long pauses: a wait of up to five minutes is waited out.
        "retry": RetryPolicy(
            max_attempts=6, base_delay=15.0, max_delay=300.0, max_retry_after=300.0
        ),
        "status_map": {422: RateLimited},
    }
    return SourceClient(SOURCE, **{**settings, **overrides})


def _epoch(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp())


def _post(raw: Any) -> ArchivePost | None:
    """The post, or None if it lacks a usable id or creation time."""
    try:
        return ArchivePost(id=raw["id"], created_utc=raw["created_utc"], raw=raw)
    except (KeyError, TypeError, ValueError):  # pydantic's ValidationError is a ValueError
        return None


def _parse_posts(data: Any) -> tuple[list[ArchivePost], int]:
    """(the page's posts, how many it held). A malformed post is skipped; a page of
    nothing but is BadData."""
    raw_posts = data["data"]
    if not isinstance(raw_posts, list):
        raise TypeError("data is not a list")
    posts = [post for raw in raw_posts if (post := _post(raw)) is not None]
    skipped = len(raw_posts) - len(posts)
    if skipped and not posts:
        raise BadData(f"{SOURCE}: no readable posts in {skipped}", source=SOURCE)
    if skipped:
        logger.warning("%s skipped %d malformed posts", SOURCE, skipped)
    return posts, len(raw_posts)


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
        """One page of the posts created between `after` and `before` (epoch seconds).

        A post without an id or creation time is skipped, with a warning.
        """
        posts, _ = await self._page(subreddit, after, before, limit, sort)
        return posts

    async def _page(
        self, subreddit: str, after: int, before: int, limit: int, sort: str
    ) -> tuple[list[ArchivePost], int]:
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
                page, size = await self._page(subreddit, after, before, PAGE_SIZE, "asc")
                found_new = False
                for post in page:
                    if post.id not in seen:
                        seen.add(post.id)
                        found_new = True
                        yield post
                if size < PAGE_SIZE or not found_new:  # size counts skipped posts too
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
