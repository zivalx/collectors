"""Connectors - framework-agnostic data collectors behind one source guard.

Subpackages: reddit, arctic_shift, telegram, youtube, twitter, pytrends, gnews,
marketaux, polymarket, yahoo, coingecko, polygon, finnhub, alphavantage,
exchangerate, fear_greed, sp500, sec, congress. `common` holds the guard.
"""

__version__ = "0.2.1"

# Import common utilities so they're available at package level
from connectors.common import (
    BaseClientConfig,
    BaseCollectSpec,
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
    SourceClient,
    RetryPolicy,
    CircuitBreaker,
    BreakerPolicy,
    StatusStore,
    InMemoryStatusStore,
    JsonFileStatusStore,
    SourceStatus,
    SourceState,
    expect,
    guarded,
    configure,
    source_statuses,
)
from connectors.common.logging_config import setup_logging, disable_logging

__all__ = [
    '__version__',
    # Common exports
    'BaseClientConfig',
    'BaseCollectSpec',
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
    # Logging
    'setup_logging',
    'disable_logging',
]
