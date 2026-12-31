"""SEC EDGAR: company tickers, full-text search, Form 4 documents and company data.

SEC fair access: every request names a real contact in `User-Agent` and the rate stays
under 10 requests per second. SEC answers 403 when that rate is exceeded.
"""

import logging
import unicodedata
from collections.abc import Callable, Collection, Sequence
from datetime import date
from typing import Any, TypeVar

import httpx
from pydantic import Field

from connectors.common.completeness import expect
from connectors.common.config import BaseClientConfig
from connectors.common.exceptions import (
    BadData,
    Incomplete,
    InvalidConfigError,
    NotFound,
    RateLimited,
)
from connectors.common.source_client import RetryPolicy, SourceClient
from connectors.sec.facts import (
    DATA_SOURCE,
    parse_company_facts,
    parse_filing_page,
    parse_submissions,
    tag_set,
)
from connectors.sec.models import (
    ARCHIVES,
    CompanyRecord,
    CompanyTicker,
    EftsHit,
    EftsResult,
    Fact,
    Form4Ref,
)

logger = logging.getLogger(__name__)

T = TypeVar("T")

SOURCE = "sec"
PACE_KEY = "sec.gov"  # SEC limits per IP, so its hosts share one rate and one pause
MAX_PER_SECOND = 10.0
GENERIC_UA = "connectors/0.2 (SEC reader)"
TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
EFTS_URL = "https://efts.sec.gov/LATEST/search-index"
FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/{name}"
PAGE_SIZE = 100
MIN_TICKERS = 1000
FORM4_TYPES = ("4", "4/A")

__all__ = [
    "ARCHIVES",
    "EFTS_URL",
    "GENERIC_UA",
    "MAX_PER_SECOND",
    "SecClient",
    "SecClientConfig",
]


class SecClientConfig(BaseClientConfig):
    """The EDGAR identity ("Name email") and HTTP settings."""

    identity: str | None = None
    requests_per_second: float = Field(default=4.0, gt=0)
    timeout: int = Field(default=30, description="Request timeout in seconds")


def _build_http(config: SecClientConfig, **overrides: Any) -> SourceClient:
    """The connector's SourceClient. `overrides` are for test doubles."""
    identity = (config.identity or "").strip()
    settings: dict[str, Any] = {
        "headers": {
            "User-Agent": identity or GENERIC_UA,
            "Accept-Encoding": "gzip, deflate",
        },
        "timeout": config.timeout,
        "per_second": config.requests_per_second,
        "pace_key": PACE_KEY,
        "retry": RetryPolicy(max_attempts=3, base_delay=5.0, max_delay=120.0),
        "status_map": {403: RateLimited},
    }
    return SourceClient(SOURCE, **{**settings, **overrides})


def _parse_tickers(data: Any) -> list[CompanyTicker]:
    return [
        CompanyTicker(cik=entry["cik_str"], ticker=entry["ticker"].upper(), title=entry["title"])
        for entry in data.values()
        if "ticker" in entry and "title" in entry
    ]


def _hit(raw: Any) -> EftsHit | None:
    """One search hit, or None if it cannot be read. Its `_id` is `<accession>:<file>`."""
    try:
        accession, _, name = str(raw.get("_id", "")).partition(":")
        source = raw.get("_source") or {}
        if not accession or not name:
            return None
        try:
            filed = date.fromisoformat(str(source.get("file_date", ""))[:10])
        except ValueError:
            filed = None
        return EftsHit(
            accession_no=accession,
            file_name=name,
            form=str(source.get("form") or "").upper(),
            file_date=filed,
            ciks=tuple(str(c) for c in source.get("ciks") or []),
            tickers=tuple(str(t).upper() for t in source.get("tickers") or []),
            raw=raw,
        )
    except (AttributeError, TypeError, ValueError):
        return None


def _parse_page(data: Any) -> tuple[list[Any], int]:
    hits = data["hits"]["hits"]
    if not isinstance(hits, list):
        raise TypeError("hits is not a list")
    return hits, int(data["hits"]["total"]["value"])


def _form4_ref(hit: EftsHit) -> Form4Ref | None:
    """The hit as a Form 4 ownership XML, or None if it is not one."""
    ciks = tuple(c for c in hit.ciks if c.strip().isdigit())
    if not hit.file_name.lower().endswith(".xml") or not ciks or hit.form not in FORM4_TYPES:
        return None
    return Form4Ref(
        accession_no=hit.accession_no,
        form=hit.form,
        filed_on=hit.file_date,
        xml_name=hit.file_name,
        ciks=ciks,
    )


def _check_xml(response: httpx.Response) -> None:
    start = response.content.lstrip()[:15].lower()
    if not start or start.startswith((b"<!doctype html", b"<html")):
        raise BadData(f"{SOURCE}: expected an XML document", source=SOURCE)


class SecClient:
    """SEC EDGAR through the source guard. Errors are `SourceError`s."""

    def __init__(self, config: SecClientConfig, *, http: SourceClient | None = None):
        if config.requests_per_second > MAX_PER_SECOND:
            raise InvalidConfigError(
                f"SEC fair access allows at most {MAX_PER_SECOND:g} requests per second"
            )
        # It is sent as a header. The message must not repeat it: it names a person.
        identity = (config.identity or "").strip()
        if any(unicodedata.category(char) == "Cc" for char in identity):
            raise InvalidConfigError("the EDGAR identity has control characters")
        self.config = config
        self._owns_http = http is None
        self._http = _build_http(config) if http is None else http
        # Its own breaker; connections and pacing are `_http`'s, so only that is closed.
        self._data_http = self._http.with_source(DATA_SOURCE)

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    async def __aenter__(self) -> "SecClient":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    def _require_identity(self) -> None:
        if not (self.config.identity or "").strip():
            raise InvalidConfigError("SEC requests need an EDGAR identity")

    async def get_company_tickers(self) -> list[CompanyTicker]:
        """SEC's list of tickers. Allowed without an identity."""
        tickers = await self._http.get_parsed(TICKERS_URL, _parse_tickers)
        expect(tickers, min_count=MIN_TICKERS, source=SOURCE, what="tickers")
        return tickers

    async def search_filings(
        self,
        forms: Sequence[str],
        start: date,
        end: date,
        *,
        query: str | None = None,
        max_pages: int = 30,
    ) -> EftsResult:
        """Full-text search hits for `forms` filed between `start` and `end` (EDGAR dates)."""
        self._require_identity()
        params = {
            "dateRange": "custom",
            "startdt": start.isoformat(),
            "enddt": end.isoformat(),
            "forms": ",".join(forms),
        }
        if query:
            params["q"] = query

        hits: dict[tuple[str, str], EftsHit] = {}  # pages can overlap
        total = read = malformed = 0
        for page in range(max_pages):
            paging = {"from": str(page * PAGE_SIZE)} if page else {}
            rows, total = await self._http.get_parsed(
                EFTS_URL, _parse_page, params={**params, **paging}
            )
            read += len(rows)
            for row in rows:
                hit = _hit(row)
                if hit is None:
                    malformed += 1
                else:
                    hits.setdefault((hit.accession_no, hit.file_name), hit)
            if not rows or (page + 1) * PAGE_SIZE >= total:
                break
        if malformed:
            logger.info("source_skipped_hits source=%s count=%d", SOURCE, malformed)
        truncated = read < total
        if truncated:
            logger.warning("source_truncated source=%s read=%d total=%d", SOURCE, read, total)
        return EftsResult(hits=list(hits.values()), total=total, truncated=truncated)

    async def search_form4_filings(self, start: date, end: date) -> list[Form4Ref]:
        """Form 4 and 4/A filings with an ownership XML, one per accession.

        EDGAR's full-text search may cap the window; a warning is logged and the
        list is what was read. Use `search_filings` for `EftsResult.truncated`.
        """
        result = await self.search_filings(("4",), start, end)
        refs: dict[str, Form4Ref] = {}
        for hit in result.hits:
            ref = _form4_ref(hit)
            if ref is not None:
                refs.setdefault(ref.accession_no, ref)
        return list(refs.values())

    async def fetch_form4_xml(self, ref: Form4Ref) -> bytes:
        """The filing's ownership document, for `parse_form4`."""
        self._require_identity()
        response = await self._http.get(ref.xml_url, validate=_check_xml)
        return response.content

    async def get_company_facts(
        self, cik: int, tags: Collection[str] | None = None
    ) -> list[Fact]:
        """Every figure the company has filed, or those of `tags` in any taxonomy.

        `NotFound` means SEC has no tagged figures for this number.
        """
        self._require_identity()
        wanted = tag_set(tags)  # before the request: a wrong argument is not bad data
        return await self._read(
            FACTS_URL.format(cik=cik), lambda content: parse_company_facts(content, wanted)
        )

    async def get_submissions(self, cik: int, *, older: bool = False) -> CompanyRecord:
        """The company and its recent filings; with `older`, the earlier pages too.

        `NotFound` means SEC has no such company; an older page that is missing
        is `Incomplete`.
        """
        self._require_identity()
        record, pages = await self._read(
            SUBMISSIONS_URL.format(name=f"CIK{cik:010d}.json"),
            lambda content: parse_submissions(content, older),
        )
        if not older:
            return record
        filings = list(record.filings)
        for read, name in enumerate(pages):
            try:
                filings += await self._read(SUBMISSIONS_URL.format(name=name), parse_filing_page)
            except NotFound:
                raise Incomplete(
                    f"{DATA_SOURCE}: an older page of filings is missing",
                    got=read,
                    required=len(pages),
                    source=DATA_SOURCE,
                ) from None
        return record.model_copy(update={"filings": tuple(filings)})

    async def _read(self, url: str, parse: Callable[[bytes], T]) -> T:
        return await self._data_http.get_parsed_in_thread(url, parse)
