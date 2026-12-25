"""Finnhub connector: stock quotes."""

from connectors.finnhub.client import FinnhubClient, FinnhubClientConfig
from connectors.finnhub.models import FinnhubQuote

__all__ = [
    "FinnhubClient",
    "FinnhubClientConfig",
    "FinnhubQuote",
]
