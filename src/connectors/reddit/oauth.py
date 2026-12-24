"""Reddit's documented API: an application-only token and `GET /r/{sub}/new`.

Uses the caller's own "script" app (client credentials grant). It is polite by
construction: at most one request per `min_interval` seconds, and a nearly spent
`X-Ratelimit-*` window is waited out.
"""

import base64
import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

import httpx

from connectors.common.exceptions import AuthFailed, BadData, NotFound
from connectors.common.source_client import RetryPolicy, SourceClient

logger = logging.getLogger(__name__)

SOURCE = "reddit"
TOKEN_URL = "https://www.reddit.com/api/v1/access_token"
API_BASE = "https://oauth.reddit.com"
PACE_KEY = "reddit.com"  # the token and API hosts share one rate
_TOKEN_MARGIN_SECONDS = 60


@dataclass(frozen=True)
class RedditListingPost:
    id: str
    fullname: str
    subreddit: str
    title: str
    text: str
    created: datetime
    url: str  # permalink on reddit.com
    score: int
    num_comments: int
    stickied: bool
    # the listing child's original `data` dict, kept for the optional raw archive
    raw: dict = field(default_factory=dict, compare=False, hash=False, repr=False)


@dataclass(frozen=True)
class RedditListingPage:
    posts: list[RedditListingPost]
    after: str | None


def _build_http(user_agent: str, min_interval: float, **overrides: Any) -> SourceClient:
    """The connector's SourceClient. `overrides` are for test doubles."""
    settings: dict[str, Any] = {
        "headers": {"User-Agent": user_agent},
        "timeout": 30.0,
        "per_second": 1 / min_interval if min_interval > 0 else None,
        "pace_key": PACE_KEY,
        "retry": RetryPolicy(max_attempts=4, base_delay=2.0),
        # A subreddit that does not exist redirects to the subreddit search.
        "follow_redirects": False,
        "status_map": {302: NotFound},
    }
    return SourceClient(SOURCE, **{**settings, **overrides})


def _parse_post(child: Any) -> RedditListingPost | None:
    try:
        d = child["data"]
        return RedditListingPost(
            id=str(d["id"]),
            fullname=str(d.get("name") or f"t3_{d['id']}"),
            subreddit=str(d.get("subreddit", "")),
            title=str(d.get("title") or ""),
            text=str(d.get("selftext") or ""),
            created=datetime.fromtimestamp(float(d["created_utc"]), timezone.utc),
            url="https://www.reddit.com" + str(d["permalink"]),
            score=int(d.get("score") or 0),
            num_comments=int(d.get("num_comments") or 0),
            stickied=bool(d.get("stickied")),
            raw=d,
        )
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        logger.warning("reddit: skipped a malformed post")
        return None


def _parse_listing(body: Any) -> RedditListingPage:
    data = body["data"]
    children = data["children"]
    if not isinstance(children, list):
        raise TypeError("children is not a list")
    posts = [post for child in children if (post := _parse_post(child)) is not None]
    return RedditListingPage(posts=posts, after=data.get("after"))


class RedditOAuthClient:
    """Listings through the source guard. Errors are `SourceError`s."""

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        user_agent: str,
        *,
        http: SourceClient | None = None,
        min_interval: float = 1.0,
    ):
        self._owns_http = http is None
        self._http = _build_http(user_agent, min_interval) if http is None else http
        credentials = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
        self._basic_auth = f"Basic {credentials}"
        self._http.add_secret(client_secret)
        self._http.add_secret(credentials)
        self._token: str | None = None
        self._token_expires_at = 0.0
        self._clock = time.monotonic

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    async def __aenter__(self) -> "RedditOAuthClient":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def fetch_new(
        self, subreddit: str, after: str | None = None, limit: int = 100
    ) -> RedditListingPage:
        """One page of `/r/{subreddit}/new`, newest first."""
        url = f"{API_BASE}/r/{quote(subreddit, safe='+')}/new"
        params: dict[str, Any] = {"limit": limit, "raw_json": 1}
        if after:
            params["after"] = after
        # None means the token was refused: it may have been revoked, so get
        # another. A second refusal is classified, as `AuthFailed`.
        page = await self._listing(url, params, pass_statuses={401})
        if page is None:
            self._token = None
            page = await self._listing(url, params)
        return page

    async def _listing(
        self, url: str, params: Mapping[str, Any], **kw: Any
    ) -> RedditListingPage | None:
        token = await self._ensure_token()
        return await self._http.get_parsed(
            url,
            _parse_listing,
            params=params,
            headers={"Authorization": f"bearer {token}"},
            validate=self._note_rate_limit,
            **kw,
        )

    def _note_rate_limit(self, response: httpx.Response) -> None:
        """Hold the next request until the window resets, if it is nearly spent."""
        try:
            remaining = float(response.headers.get("X-Ratelimit-Remaining", ""))
            reset = float(response.headers.get("X-Ratelimit-Reset", ""))
        except ValueError:
            return
        if remaining < 2 and reset > 0:
            self._http.pause(str(response.request.url), reset)

    async def _ensure_token(self) -> str:
        if self._token and self._clock() < self._token_expires_at:
            return self._token
        granted: list[tuple[str, float]] = []

        def read_token(response: httpx.Response) -> None:
            status = response.status_code
            if status in (400, 401, 403):
                raise AuthFailed(
                    f"{SOURCE}: token request rejected: HTTP {status}",
                    source=SOURCE,
                    status=status,
                )
            try:
                body = response.json()
                token = body["access_token"]
                expires_in = float(body.get("expires_in", 3600))
                if not isinstance(token, str) or not token:
                    raise TypeError("access_token is not a string")
            except (ValueError, KeyError, TypeError):
                raise BadData(
                    f"{SOURCE}: unexpected token response", source=SOURCE, status=status
                ) from None
            granted[:] = [(token, expires_in)]

        await self._http.post(
            TOKEN_URL,
            headers={"Authorization": self._basic_auth},
            data={"grant_type": "client_credentials"},
            pass_statuses={400, 401, 403},
            validate=read_token,
        )
        token, expires_in = granted[0]
        self._http.add_secret(token)
        self._token = token
        self._token_expires_at = self._clock() + max(expires_in - _TOKEN_MARGIN_SECONDS, 0)
        return token
