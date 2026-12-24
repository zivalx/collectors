"""Common exception classes for all connectors."""

from datetime import datetime
from typing import ClassVar


class ConnectorError(Exception):
    """Base exception for all connector errors."""
    pass


class AuthenticationError(ConnectorError):
    """Authentication failed."""
    pass


class RateLimitError(ConnectorError):
    """Rate limit exceeded."""
    pass


class InvalidConfigError(ConnectorError):
    """Invalid configuration provided."""
    pass


class DataFetchError(ConnectorError):
    """Failed to fetch data from source."""
    pass


class SourceError(ConnectorError):
    """An outside source failed. Callers pass messages that are already redacted."""

    trips_breaker: ClassVar[bool] = True

    def __init__(
        self,
        message: str = "",
        *,
        source: str | None = None,
        status: int | None = None,
        retry_after: float | None = None,
    ):
        super().__init__(message)
        self.source = source
        self.status = status
        self.retry_after = retry_after


class RateLimited(SourceError, RateLimitError):  # noqa: N818
    """The source asked us to slow down."""


class Blocked(SourceError, DataFetchError):  # noqa: N818
    """The source refused to serve us."""


class SourceDown(SourceError, DataFetchError):  # noqa: N818
    """The source is unreachable or failing."""


class AuthFailed(SourceError, AuthenticationError):  # noqa: N818
    """The source rejected our credentials."""


class BadData(SourceError, DataFetchError):  # noqa: N818
    """The source answered with something we cannot use."""


class NotFound(SourceError, DataFetchError):  # noqa: N818
    """The source does not have what was asked for."""

    trips_breaker = False


class Incomplete(SourceError, DataFetchError):  # noqa: N818
    """The source returned fewer records than required."""

    trips_breaker = False

    def __init__(
        self,
        message: str = "",
        *,
        got: int,
        required: int,
        source: str | None = None,
    ):
        super().__init__(message, source=source)
        self.got = got
        self.required = required


class SourceCoolingDown(SourceError, DataFetchError):  # noqa: N818
    """The source was not called because it is cooling down."""

    trips_breaker = False

    def __init__(self, source: str, until: datetime | None):
        suffix = f" until {until.isoformat()}" if until else ""
        super().__init__(f"{source} is cooling down{suffix}", source=source)
        self.until = until


RETRYABLE: tuple[type[SourceError], ...] = (RateLimited, SourceDown)
