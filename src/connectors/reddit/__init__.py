"""Reddit data connector.

`RedditCollector` needs asyncpraw, an optional extra, so it is imported only when
asked for. The OAuth listing client needs nothing beyond the core dependencies.
"""

from typing import Any

from connectors.reddit.models import (
    RedditClientConfig,
    RedditCollectSpec,
    RedditPost,
)
from connectors.reddit.oauth import (
    RedditListingPage,
    RedditListingPost,
    RedditOAuthClient,
)

__all__ = [
    'RedditCollector',
    'RedditClientConfig',
    'RedditCollectSpec',
    'RedditPost',
    'RedditListingPage',
    'RedditListingPost',
    'RedditOAuthClient',
]


def __getattr__(name: str) -> Any:
    if name == 'RedditCollector':
        from connectors.reddit.collector import RedditCollector

        return RedditCollector
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
