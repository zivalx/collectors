"""SEC EDGAR connector: tickers, full-text search, Form 4 and recent filings."""

from connectors.sec.client import SecClient, SecClientConfig
from connectors.sec.filings import recent_filings
from connectors.sec.form4 import Form4Filing, Form4ParseError, parse_form4
from connectors.sec.models import CompanyTicker, EftsHit, EftsResult, FilingSummary, Form4Ref

__all__ = [
    "CompanyTicker",
    "EftsHit",
    "EftsResult",
    "FilingSummary",
    "Form4Filing",
    "Form4ParseError",
    "Form4Ref",
    "SecClient",
    "SecClientConfig",
    "parse_form4",
    "recent_filings",
]
