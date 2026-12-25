"""The guarded HTTP client for the House Clerk and Senate eFD sites.

At most one request per second and an identified User-Agent. Each chamber is its own source, so
one refusing does not cool the other down.
"""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, Literal

import httpx

from connectors.common.source_client import RetryPolicy, SourceClient

PER_SECOND = 1.0
GENERIC_UA = "connectors/0.2 (congress disclosures reader)"


def user_agent(identity: str | None, app: str = "connectors/0.2") -> str:
    """`"<app> (<identity>)"`; pass your app's name and version as `app`."""
    identity = (identity or "").strip()
    return f"{app} ({identity})" if identity else GENERIC_UA


def congress_http(
    chamber: Literal["house", "senate"],
    *,
    user_agent: str,
    per_second: float = PER_SECOND,
    transport: httpx.AsyncBaseTransport | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    **overrides: Any,
) -> SourceClient:
    """The chamber's SourceClient. `overrides` are for test doubles."""
    settings: dict[str, Any] = {
        "headers": {"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"},
        "per_second": min(per_second, PER_SECOND),
        "follow_redirects": True,
        "retry": RetryPolicy(max_attempts=3, base_delay=5.0, max_delay=120.0),
        "transport": transport,
        "sleep": sleep,
    }
    return SourceClient(f"congress_{chamber}", **{**settings, **overrides})
