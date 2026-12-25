"""MarketAux connector: financial news with entity sentiment."""

from connectors.marketaux.client import MarketauxClient, MarketauxClientConfig
from connectors.marketaux.models import MarketauxArticle, MarketauxEntity

__all__ = [
    "MarketauxArticle",
    "MarketauxClient",
    "MarketauxClientConfig",
    "MarketauxEntity",
]
