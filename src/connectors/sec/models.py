"""Records the SEC connector returns."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict

ARCHIVES = "https://www.sec.gov/Archives/edgar/data"


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True)


class CompanyTicker(_Record):
    cik: int
    ticker: str
    title: str


class EftsHit(_Record):
    accession_no: str
    file_name: str
    form: str
    file_date: date | None
    ciks: tuple[str, ...]
    tickers: tuple[str, ...]
    raw: dict[str, Any]


class EftsResult(_Record):
    hits: list[EftsHit]
    total: int
    truncated: bool  # fewer hits were read than the search matched


class Form4Ref(_Record):
    accession_no: str
    form: str
    filed_on: date | None
    xml_name: str
    ciks: tuple[str, ...]

    @property
    def xml_url(self) -> str:
        # Any CIK on the filing resolves the archive path.
        return f"{ARCHIVES}/{int(self.ciks[0])}/{self.accession_no.replace('-', '')}/{self.xml_name}"


class FilingSummary(_Record):
    form: str
    filed: date | None
    description: str
    accession_no: str


class Fact(_Record):
    """One figure of a company as one filing reports it."""

    taxonomy: str
    tag: str
    unit: str
    start: date | None  # None for a balance-sheet item
    end: date
    value: Decimal
    accession_no: str
    form: str
    filed: date


class FilingRow(_Record):
    accession_no: str
    form: str
    filed: date
    accepted_at: datetime | None
    period_end: date | None


class CompanyRecord(_Record):
    cik: int
    name: str
    sic: str | None
    sic_description: str | None
    fiscal_year_end: str | None  # "MMDD"
    entity_type: str | None
    tickers: tuple[str, ...]
    filings: tuple[FilingRow, ...]
