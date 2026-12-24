"""Senate eFD (efdsearch.senate.gov): usage agreement, PTR search, electronic PTR pages.

The site shows a usage agreement (personal, non-commercial use) before any search. The owner approved
that trender accepts it programmatically once per session: GET `/search/home/`, read the form's CSRF
token, POST `prohibition_agreement=1`. The search data endpoint (`/search/report/data/`, report type
11 = Periodic Transaction Report) then pages the reports as DataTables JSON. Electronic reports
(`/search/view/ptr/<id>/`) are HTML tables; paper ones (`/search/view/paper/<id>/`) are scanned
images and are stored unparsed with their link.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date
from html import unescape
from html.parser import HTMLParser

import httpx

from connectors.common.exceptions import BadData, Blocked
from connectors.common.source_client import SourceClient
from connectors.congress.common import (
    EXCHANGE,
    OWNER_SELF,
    PURCHASE,
    SALE,
    SALE_PARTIAL,
    ParsedReport,
    TradeRow,
    clean_ticker,
    parse_amount,
    parse_us_date,
    squash,
)

logger = logging.getLogger(__name__)

SOURCE = "congress_senate"

ROOT = "https://efdsearch.senate.gov"
HOME_URL = f"{ROOT}/search/home/"
SEARCH_URL = f"{ROOT}/search/"
DATA_URL = f"{ROOT}/search/report/data/"
PTR_REPORT_TYPE = "[11]"
PAGE_SIZE = 100
MAX_PAGES = 20

_TOKEN = re.compile(
    r"""<input[^>]*name=["']csrfmiddlewaretoken["'][^>]*value=["']([^"']+)["']"""
    r"""|<input[^>]*value=["']([^"']+)["'][^>]*name=["']csrfmiddlewaretoken["']""",
    re.I,
)
_LINK = re.compile(r"""href=["'](/search/view/(ptr|paper)/([A-Za-z0-9-]+)/?)["']""", re.I)

OWNERS = {"self": OWNER_SELF, "spouse": "SP", "joint": "JT", "child": "DC", "dependent child": "DC"}
TYPES = {
    "purchase": PURCHASE,
    "sale (full)": SALE,
    "sale": SALE,
    "sale (partial)": SALE_PARTIAL,
    "exchange": EXCHANGE,
}
ASSET_TYPES = {
    "stock": "ST",
    "stock option": "OP",
    "corporate bond": "CS",
    "municipal security": "GS",
    "government security": "GS",
    "mutual fund": "MF",
    "exchange traded fund": "EF",
    "cryptocurrency": "CT",
    "non-public stock": "PS",
    "other securities": "OT",
}


class AgreementError(Blocked):
    """The usage-agreement page did not look as expected (no form, or the POST was not accepted)."""


@dataclass(frozen=True)
class SenateRef:
    report_id: str
    kind: str  # electronic | paper
    member_name: str
    office: str
    filed_on: date
    path: str

    @property
    def url(self) -> str:
        return f"{ROOT}{self.path}"


def _token(html: str) -> str | None:
    m = _TOKEN.search(html)
    return (m.group(1) or m.group(2)) if m else None


def parse_search_rows(data: dict) -> tuple[list[SenateRef], int]:
    """(PTR refs on this page, total records). Rows without a PTR link or date are skipped."""
    try:
        total = int(data.get("recordsTotal") or data.get("recordsFiltered") or 0)
    except (TypeError, ValueError):
        total = 0
    refs: list[SenateRef] = []
    for row in data.get("data") or []:
        try:
            first, last, office, link_html, filed = (str(c) for c in row[:5])
        except (TypeError, ValueError):
            continue
        m = _LINK.search(link_html)
        filed_on = parse_us_date(filed)
        if m is None or filed_on is None:
            continue
        refs.append(SenateRef(
            report_id=m.group(3).lower(),
            kind="paper" if m.group(2).lower() == "paper" else "electronic",
            member_name=squash(f"{first} {last}"),
            office=squash(unescape(office)),
            filed_on=filed_on,
            path=m.group(1) if m.group(1).endswith("/") else m.group(1) + "/",
        ))
    return refs, total


def _at_agreement(response: httpx.Response) -> bool:
    """Whether the request ended up on the agreement page."""
    return response.url.path.rstrip("/") == "/search/home"


def _check_form(response: httpx.Response) -> None:
    if _token(response.text) is None:
        raise AgreementError("no agreement form on the eFD home page", source=SOURCE)


def _check_accepted(response: httpx.Response) -> None:
    if _at_agreement(response) and _token(response.text):
        raise AgreementError("eFD did not accept the usage agreement", source=SOURCE)


class SenateSession:
    """One agreed eFD session on a `SourceClient` (cookies live in the client).

    Errors are `SourceError`s.
    """

    def __init__(self, http: SourceClient) -> None:
        self.http = http
        self.agreed = False

    async def accept_agreement(self) -> None:
        landing = await self.http.get(HOME_URL, validate=_check_form)
        await self.http.post(
            HOME_URL,
            data={"csrfmiddlewaretoken": _token(landing.text), "prohibition_agreement": "1"},
            headers={"Referer": HOME_URL},
            validate=_check_accepted,
        )
        self.agreed = True
        logger.info("congress_senate_agreement_accepted")

    def _csrf(self) -> str:
        cookies = self.http.cookies
        return cookies.get("csrftoken") or cookies.get("csrf") or ""

    def _check_still_agreed(self, response: httpx.Response) -> None:
        if _at_agreement(response):
            self.agreed = False
            raise AgreementError("eFD kept asking for the agreement", source=SOURCE)

    async def search_ptrs(self, start: date, end: date | None = None) -> list[SenateRef]:
        """PTRs submitted from `start` (inclusive), newest pages first as the site returns them."""
        if not self.agreed:
            await self.accept_agreement()
        refs: dict[str, SenateRef] = {}
        for page in range(MAX_PAGES):
            form = {
                "start": str(page * PAGE_SIZE),
                "length": str(PAGE_SIZE),
                "report_types": PTR_REPORT_TYPE,
                "filer_types": "[]",
                "submitted_start_date": start.strftime("%m/%d/%Y 00:00:00"),
                "submitted_end_date": end.strftime("%m/%d/%Y 23:59:59") if end else "",
                "candidate_state": "",
                "senator_state": "",
                "office_id": "",
                "first_name": "",
                "last_name": "",
                "csrfmiddlewaretoken": self._csrf(),
            }
            page_refs, total = await self._search_page(form)
            for r in page_refs:
                refs.setdefault(r.report_id, r)
            if not page_refs or (page + 1) * PAGE_SIZE >= total:
                break
        else:
            logger.warning("congress_senate_search_page_cap pages=%d", MAX_PAGES)
        return list(refs.values())

    async def _search_page(self, form: dict[str, str]) -> tuple[list[SenateRef], int]:
        parsed: list[tuple[list[SenateRef], int]] = []

        def read(response: httpx.Response) -> None:
            self._check_still_agreed(response)
            try:
                data = response.json()
                if not isinstance(data["data"], list):
                    raise TypeError("data is not a list")
                parsed[:] = [parse_search_rows(data)]
            except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
                raise BadData(f"{SOURCE}: unexpected search payload", source=SOURCE) from None
            if data["data"] and not parsed[0][0]:  # rows, yet none readable: a layout change
                raise BadData(f"{SOURCE}: no readable rows in search page", source=SOURCE)

        await self.http.post(DATA_URL, data=form, headers={"Referer": SEARCH_URL}, validate=read)
        return parsed[0]

    async def fetch_report(self, url: str) -> str:
        """An electronic PTR page's HTML; renews an expired agreement session once."""
        if not self.agreed:
            await self.accept_agreement()
        headers = {"Referer": SEARCH_URL}
        resp = await self.http.get(url, headers=headers)
        if _at_agreement(resp):  # bounced to the agreement page: the session expired
            self.agreed = False
            await self.accept_agreement()
            resp = await self.http.get(url, headers=headers, validate=self._check_still_agreed)
        return resp.text

    async def fetch_ptr(self, ref: SenateRef) -> ParsedReport:
        """The report's rows. A paper report is a scan: `readable=False`, without a request."""
        if ref.kind == "paper":
            return ParsedReport(readable=False)
        return parse_senate_ptr_html(await self.fetch_report(ref.url))


# --- electronic PTR page ----------------------------------------------------------------------


class _Tables(HTMLParser):
    """Collect every table as rows of cells; a cell is its list of text fragments (block-split)."""

    _BLOCK = {"div", "br", "p", "li"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[list[list[list[str]]]] = []
        self._depth = 0
        self._row: list[list[str]] | None = None
        self._cell: list[str] | None = None
        self._buf: list[str] = []

    def _flush(self) -> None:
        if self._cell is not None:
            text = squash("".join(self._buf))
            if text:
                self._cell.append(text)
        self._buf = []

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._depth += 1
            self.tables.append([])
        elif tag == "tr" and self._depth:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell, self._buf = [], []
        elif tag in self._BLOCK:
            self._flush()

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._flush()
            self._row.append(self._cell)
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._row:
                self.tables[-1].append(self._row)
            self._row = None
        elif tag == "table" and self._depth:
            self._depth -= 1
        elif tag in self._BLOCK:
            self._flush()

    def handle_data(self, data):
        if self._cell is not None:
            self._buf.append(data)


def _norm(header: str) -> str:
    return squash(header).lower()


def _value(cells: list[list[str]], col: dict[str, int], name: str) -> list[str]:
    i = col.get(name)
    return cells[i] if i is not None and i < len(cells) else []


def parse_senate_ptr_html(html: str) -> ParsedReport:
    parser = _Tables()
    parser.feed(html or "")
    for table in parser.tables:
        if not table:
            continue
        headers = [_norm(" ".join(c)) for c in table[0]]
        if "transaction date" not in headers or "asset name" not in headers:
            continue
        col = {h: i for i, h in enumerate(headers)}
        report = ParsedReport()
        for idx, cells in enumerate(table[1:]):
            first = lambda name: (_value(cells, col, name) or [""])[0]  # noqa: E731
            tdate = parse_us_date(first("transaction date"))
            tx_type = TYPES.get(_norm(first("type")))
            name_parts = _value(cells, col, "asset name")
            if tdate is None or tx_type is None or not name_parts:
                report.skipped_rows += 1
                continue
            ticker_text = first("ticker")
            comment = " ".join(_value(cells, col, "comment")).strip()
            extra = " ".join(name_parts[1:]).strip()
            description = squash(" ".join(p for p in (extra, "" if comment in ("", "--") else comment) if p))
            amount = squash(" ".join(_value(cells, col, "amount")))
            low, high = parse_amount(amount)
            asset_type_text = _norm(first("asset type"))
            report.rows.append(TradeRow(
                row_index=idx,
                owner=OWNERS.get(_norm(first("owner")), OWNER_SELF),
                asset_name=name_parts[0],
                ticker=None if ticker_text.strip() in ("", "--") else clean_ticker(ticker_text),
                asset_type=ASSET_TYPES.get(asset_type_text, "OT" if asset_type_text else None),
                transaction_type=tx_type,
                transaction_date=tdate,
                notification_date=None,
                amount_low=low,
                amount_high=high,
                amount_text=amount,
                description=description or None,
            ))
        return report
    return ParsedReport(readable=False)
