"""Common utilities and base classes for all connectors."""

from connectors.common.config import BaseClientConfig, BaseCollectSpec
from connectors.common.breaker import BreakerPolicy, CircuitBreaker
from connectors.common.completeness import expect
from connectors.common.exceptions import (
    ConnectorError,
    AuthenticationError,
    RateLimitError,
    InvalidConfigError,
    DataFetchError,
    SourceError,
    RateLimited,
    Blocked,
    SourceDown,
    NotFound,
    AuthFailed,
    BadData,
    Incomplete,
    SourceCoolingDown,
)
from connectors.common.guard import configure, guarded, source_statuses
from connectors.common.http import with_retry, RateLimiter
from connectors.common.source_client import RetryPolicy, SourceClient
from connectors.common.status import (
    InMemoryStatusStore,
    JsonFileStatusStore,
    SourceState,
    SourceStatus,
    StatusStore,
)

__all__ = [
    # Config
    'BaseClientConfig',
    'BaseCollectSpec',
    # Exceptions
    'ConnectorError',
    'AuthenticationError',
    'RateLimitError',
    'InvalidConfigError',
    'DataFetchError',
    'SourceError',
    'RateLimited',
    'Blocked',
    'SourceDown',
    'NotFound',
    'AuthFailed',
    'BadData',
    'Incomplete',
    'SourceCoolingDown',
    # HTTP utilities
    'with_retry',
    'RateLimiter',
    # Source layer
    'SourceClient',
    'RetryPolicy',
    'CircuitBreaker',
    'BreakerPolicy',
    'StatusStore',
    'InMemoryStatusStore',
    'JsonFileStatusStore',
    'SourceStatus',
    'SourceState',
    'expect',
    'guarded',
    'configure',
    'source_statuses',
]
