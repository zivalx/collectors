"""Low-level Reddit API client using asyncpraw."""

import asyncpraw
import asyncio
from typing import List, Optional
from datetime import datetime
import logging

from connectors.reddit.models import RedditClientConfig
from connectors.common.http import RateLimiter
from connectors.common.exceptions import (
    AuthenticationError,
    AuthFailed,
    Blocked,
    ConnectorError,
    DataFetchError,
    NotFound,
    RateLimited,
    SourceDown,
)
from connectors.common.classify import error_for_exception
from connectors.common.redact import redact

logger = logging.getLogger(__name__)

# asyncprawcore exception class names; matched by name so the mapping needs no SDK.
_ERRORS = {
    "TooManyRequests": RateLimited,
    "Forbidden": Blocked,
    "NotFound": NotFound,
    "Redirect": NotFound,  # an unknown subreddit redirects to the search page
    "ServerError": SourceDown,
    "RequestException": SourceDown,  # the request itself failed: connection, timeout
}


def _classify(exc: BaseException) -> ConnectorError:
    """The shared error an asyncpraw exception stands for, its message redacted."""
    message = redact(exc)
    error_class = _ERRORS.get(type(exc).__name__)
    if error_class is None:
        # Base classes too: a rejected token is a subclass of ResponseException.
        names = {cls.__name__ for cls in type(exc).__mro__}
        status = getattr(getattr(exc, "response", None), "status", None)
        if "OAuthException" in names or ("ResponseException" in names and status == 401):
            error_class = AuthFailed
    if error_class is None:
        # Timeouts and connection errors are SourceDown.
        return error_for_exception(exc, source="reddit") or DataFetchError(message)
    return error_class(message, source="reddit")


class RedditClient:
    """Low-level Reddit API client using asyncpraw.

    Handles connection lifecycle, rate limiting, and raw API calls.
    """

    def __init__(self, config: RedditClientConfig):
        """Initialize Reddit client.

        Args:
            config: Reddit client configuration with credentials
        """
        self.config = config
        self._reddit: Optional[asyncpraw.Reddit] = None
        self._rate_limiter = (
            RateLimiter(config.rate_limit) if config.rate_limit else None
        )

    async def __aenter__(self):
        """Async context manager entry - initialize Reddit client."""
        try:
            self._reddit = asyncpraw.Reddit(
                client_id=self.config.client_id,
                client_secret=self.config.client_secret,
                user_agent=self.config.user_agent,
            )
            logger.info("Reddit client initialized")
            return self
        except Exception as e:
            raise AuthenticationError(f"Failed to initialize Reddit client: {e}")

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Async context manager exit - cleanup Reddit client."""
        if self._reddit:
            await self._reddit.close()
            logger.info("Reddit client closed")

    async def fetch_submissions(
        self,
        subreddit_name: str,
        sort: str = "hot",
        limit: int = 20,
        time_filter: str = "day"
    ) -> List:
        """Fetch submissions from a subreddit.

        Extracted from trender/app/services/reddit_collector.py lines 20-32.

        Args:
            subreddit_name: Subreddit name (without r/ prefix)
            sort: Sort method (hot, new, top, rising)
            limit: Maximum submissions to fetch
            time_filter: Time filter for 'top' sort

        Returns:
            List of asyncpraw Submission objects

        Raises:
            RateLimited, Blocked, NotFound, SourceDown, AuthFailed, DataFetchError:
                If fetching fails
        """
        if self._rate_limiter:
            await self._rate_limiter.acquire()

        try:
            subreddit = await self._reddit.subreddit(subreddit_name)
            submissions = []

            # Select sort method
            if sort == "hot":
                async for submission in subreddit.hot(limit=limit):
                    submissions.append(submission)
            elif sort == "new":
                async for submission in subreddit.new(limit=limit):
                    submissions.append(submission)
            elif sort == "top":
                async for submission in subreddit.top(
                    time_filter=time_filter, limit=limit
                ):
                    submissions.append(submission)
            elif sort == "rising":
                async for submission in subreddit.rising(limit=limit):
                    submissions.append(submission)
            else:
                logger.warning(
                    f"Unknown sort method '{sort}', defaulting to 'hot'"
                )
                async for submission in subreddit.hot(limit=limit):
                    submissions.append(submission)

            logger.info(
                f"Fetched {len(submissions)} submissions from r/{subreddit_name}"
            )
            return submissions

        except Exception as e:
            error = _classify(e)
            error.args = (
                redact(
                    f"Error fetching from r/{subreddit_name}: {error}",
                    [self.config.client_secret],
                ),
            )
            raise error from None

    async def fetch_comments(self, submission) -> List[str]:
        """Fetch comments for a submission.

        Extracted from trender/app/services/reddit_collector.py lines 34-46.

        Args:
            submission: asyncpraw Submission object

        Returns:
            List of comment body texts
        """
        comments_list = []
        try:
            # Refresh submission to get comments
            submission = await self._reddit.submission(id=submission.id)

            # Expand all "MoreComments" objects
            await submission.comments.replace_more(limit=None)

            # Extract comment text
            for comment in submission.comments.list():
                if hasattr(comment, 'body'):
                    comments_list.append(comment.body)

            logger.debug(
                f"Fetched {len(comments_list)} comments for submission {submission.id}"
            )

        except Exception as e:
            logger.error(
                f"Error fetching comments for submission {submission.id}: {e}"
            )
            # Return empty list instead of failing - comments are optional

        return comments_list
