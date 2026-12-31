"""SEC EDGAR connector: tickers, full-text search, Form 4, recent filings,
company figures and submissions.
"""

from connectors.sec.client import SecClient, SecClientConfig
from connectors.sec.filings import recent_filings
from connectors.sec.form4 import Form4Filing, Form4ParseError, parse_form4
from connectors.sec.models import (
    CompanyRecord,
    CompanyTicker,
    EftsHit,
    EftsResult,
    Fact,
    FilingRow,
    FilingSummary,
    Form4Ref,
)

__all__ = [
    "CompanyRecord",
    "CompanyTicker",
    "EftsHit",
    "EftsResult",
    "Fact",
    "FilingRow",
    "FilingSummary",
    "Form4Filing",
    "Form4ParseError",
    "Form4Ref",
    "SecClient",
    "SecClientConfig",
    "parse_form4",
    "recent_filings",
]
