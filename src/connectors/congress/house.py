"""House Clerk: the yearly disclosure index and Periodic Transaction Report PDFs.

Index: `financial-pdfs/{YEAR}FD.zip` holds `{YEAR}FD.xml`, one `<Member>` per filing; PTRs have
`FilingType` P. Fetched with a conditional GET, so an unchanged index costs one 304.

PTR PDFs (`ptr-pdfs/{YEAR}/{DocID}.pdf`): pypdf's text puts each row's asset lines first, then an
anchor `<type> <date> <date> <amount>` (the amount may wrap), then grey label lines (`F S: New`,
`S O: <account>`, `D: <description>`) whose label letters come out followed by NUL characters. The
table header repeats on every page and each page ends with `Filing ID #...`. Scanned paper filings
have no text at all.
"""

from __future__ import annotations

import asyncio
import io
import logging
import re
import zipfile
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any
from xml.etree import ElementTree

import httpx

from connectors.common.exceptions import BadData, InvalidConfigError
from connectors.common.source_client import SourceClient
from connectors.congress.common import (
    OWNER_CODES,
    OWNER_SELF,
    ParsedReport,
    TradeRow,
    clean_ticker,
    parse_amount,
    parse_us_date,
    squash,
)

logger = logging.getLogger(__name__)

SOURCE = "congress_house"

BASE = "https://disclosures-clerk.house.gov/public_disc"
PTR_FILING_TYPE = "P"


class PtrParseError(BadData):
    """The document is not what it should be (not a PDF / not the index)."""


def index_url(year: int) -> str:
    return f"{BASE}/financial-pdfs/{year}FD.zip"


def pdf_url(year: int, doc_id: str) -> str:
    return f"{BASE}/ptr-pdfs/{year}/{doc_id}.pdf"


@dataclass(frozen=True)
class HouseRef:
    doc_id: str
    year: int
    member_name: str
    state: str | None
    district: str | None
    filed_on: date

    @property
    def pdf_url(self) -> str:
        return pdf_url(self.year, self.doc_id)


# --- index ------------------------------------------------------------------------------------


def _member_name(m: ElementTree.Element) -> str:
    parts = [(m.findtext(tag) or "").strip() for tag in ("First", "Last", "Suffix")]
    return squash(" ".join(p for p in parts if p))


def parse_house_index(xml: bytes) -> list[HouseRef]:
    """Every PTR in the index; members with a missing DocID or date are skipped."""
    try:
        root = ElementTree.fromstring(xml.decode("utf-8-sig", errors="replace").lstrip("﻿"))
    except ElementTree.ParseError as e:
        raise PtrParseError("House index is not XML") from e
    if root.tag != "FinancialDisclosure":
        raise PtrParseError("unexpected House index root")
    refs: list[HouseRef] = []
    skipped = 0
    for m in root.iter("Member"):
        if (m.findtext("FilingType") or "").strip() != PTR_FILING_TYPE:
            continue
        doc_id = (m.findtext("DocID") or "").strip()
        filed = parse_us_date(m.findtext("FilingDate"))
        try:
            year = int((m.findtext("Year") or "").strip() or (filed.year if filed else ""))
        except ValueError:
            year = None
        if not doc_id.isdigit() or filed is None or year is None:
            skipped += 1
            continue
        state_dst = (m.findtext("StateDst") or "").strip().upper()
        refs.append(HouseRef(
            doc_id=doc_id,
            year=year,
            member_name=_member_name(m),
            state=state_dst[:2] or None,
            district=state_dst[2:] or None,
            filed_on=filed,
        ))
    if skipped:
        logger.info("congress_house_index_skipped count=%d", skipped)
    return refs


def read_index_zip(data: bytes, year: int) -> list[HouseRef]:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            name = next((n for n in z.namelist() if n.lower() == f"{year}fd.xml"), None)
            if name is None:
                raise PtrParseError("House index zip has no XML")
            return parse_house_index(z.read(name))
    except zipfile.BadZipFile as e:
        raise PtrParseError("House index is not a zip") from e


# --- PTR text ---------------------------------------------------------------------------------

_HEADER = re.compile(
    r"ID\s+Owner\s+Asset\s+Transaction\s+Type\s+Date\s+Notification\s+Date\s+Amount\s+Cap\.\s+"
    r"Gains\s+>\s+\$200\?"
)
_FOOTER = re.compile(r"^\s*Filing ID #\s*\d+\s*$")
_TABLE_END = re.compile(r"^\s*\* For the complete list of asset type")
_LABEL = re.compile(r"^([A-Z](?: [A-Z]){0,3})\s*:\s?(.*)$")  # "F S: New", "D: text" (NULs removed)
_DATE = r"\d{1,2}/\d{1,2}/\d{4}"
_ANCHOR = re.compile(
    r"(?<!\S)(?P<type>S \(partial\)|P|S|E)\s+(?P<tdate>" + _DATE + r")\s+(?P<ndate>" + _DATE + r")\s+"
    r"(?P<amount>(?:Spouse/DC\s+)?Over\s+\$[\d,]+|\$[\d,]+\s*-\s*\$[\d,]+|\$[\d,]+)"
)
_ASSET_TYPE = re.compile(r"\[([A-Z]{2,3})\]\s*$")
_TICKER_IN_NAME = re.compile(r"\(([A-Z][A-Z0-9.\-]{0,9})\)\s*$")
_META = "\x01"  # one marker char per meta line in the scanned stream


def _import_pypdf() -> Any:
    try:
        import pypdf
    except ImportError:
        raise InvalidConfigError("install connectors[congress]") from None
    return pypdf


def pdf_text(data: bytes) -> str:
    """All pages' text (pypdf). Raises PtrParseError when the bytes are not a readable PDF."""
    PdfReader = _import_pypdf().PdfReader  # noqa: N806

    try:
        reader = PdfReader(io.BytesIO(data))
        return "\n".join((page.extract_text() or "") for page in reader.pages)
    except Exception as e:  # untrusted bytes: any pypdf failure means "not readable"
        raise PtrParseError("unreadable PDF") from e


def _is_meta(line: str) -> tuple[bool, str | None, str | None]:
    """(is a grey label line, label, value). Label lines carry NULs; the colon form is a fallback."""
    stripped = line.replace("\x00", "").strip()
    has_nul = "\x00" in line
    m = _LABEL.match(stripped)
    if m and (has_nul or len(m.group(1)) <= 3):
        return True, m.group(1).replace(" ", ""), m.group(2).strip()
    if has_nul:
        return True, stripped.replace(" ", ""), None  # a section heading ("I V D", "C S", ...)
    return False, None, None


def _table_lines(text: str) -> list[str] | None:
    """Lines of the transactions table (headers and footers removed), or None without a table."""
    text = text.replace("\r\n", "\n")
    first = _HEADER.search(text)
    if first is None:
        return None
    body = _HEADER.sub("\n", text[first.start():])
    lines: list[str] = []
    for line in body.split("\n"):
        if _TABLE_END.match(line):
            break
        if _FOOTER.match(line):
            continue
        meta, label, value = _is_meta(line)
        if meta and value is None and label not in ("FS", "SO", "D", "C", "L"):
            break  # next section heading (Investment Vehicle Details, Initial Public Offerings, ...)
        if line.strip():
            lines.append(line)
    return lines


def _asset_text(segment_lines: list[str]) -> str:
    """The asset lines of one row: after the previous row's label lines, from its owner-code line."""
    tail: list[str] = []
    for line in segment_lines:
        if line.startswith(_META):
            tail = []
        else:
            tail.append(line)
    for i in range(len(tail) - 1, -1, -1):  # a wrapped description line may precede the asset
        if tail[i].split(" ", 1)[0] in OWNER_CODES:
            tail = tail[i:]
            break
    return squash(" ".join(tail))


def _split_asset(asset: str) -> tuple[str, str, str | None, str | None]:
    owner = OWNER_SELF
    first, _, rest = asset.partition(" ")
    if first in OWNER_CODES and rest:
        owner, asset = first, rest
    asset_type = None
    m = _ASSET_TYPE.search(asset)
    if m:
        asset_type, asset = m.group(1), asset[: m.start()].strip()
    ticker = None
    m = _TICKER_IN_NAME.search(asset)
    if m:
        ticker, asset = clean_ticker(m.group(1)), asset[: m.start()].strip()
    return owner, asset, ticker, asset_type


def parse_house_ptr_text(text: str) -> ParsedReport:
    lines = _table_lines(text or "")
    if lines is None:
        return ParsedReport(readable=False)

    # One stream with each label line reduced to a marker line; descriptions kept aside by position.
    stream_lines: list[str] = []
    descriptions: dict[int, str] = {}  # stream line index -> description text
    for line in lines:
        meta, label, value = _is_meta(line)
        if meta:
            if label == "D" and value:
                descriptions[len(stream_lines)] = value
            stream_lines.append(_META)
        else:
            stream_lines.append(line.replace("\x00", "").rstrip())
    stream = "\n".join(stream_lines)
    line_starts = [0]
    for ln in stream_lines[:-1]:
        line_starts.append(line_starts[-1] + len(ln) + 1)

    def line_of(pos: int) -> int:
        lo, hi = 0, len(line_starts) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if line_starts[mid] <= pos:
                lo = mid
            else:
                hi = mid - 1
        return lo

    anchors = list(_ANCHOR.finditer(stream))
    report = ParsedReport()
    prev_end = 0
    for i, a in enumerate(anchors):
        segment = stream[prev_end : a.start()]
        asset = _asset_text(segment.split("\n"))
        next_start = anchors[i + 1].start() if i + 1 < len(anchors) else len(stream)
        desc_lines = [
            descriptions[n] for n in range(line_of(a.end()), line_of(next_start) + 1) if n in descriptions
        ]
        prev_end = a.end()
        tdate, ndate = parse_us_date(a.group("tdate")), parse_us_date(a.group("ndate"))
        if not asset or tdate is None or ndate is None:
            report.skipped_rows += 1
            continue
        owner, name, ticker, asset_type = _split_asset(asset)
        low, high = parse_amount(a.group("amount"))
        report.rows.append(TradeRow(
            row_index=i,
            owner=owner,
            asset_name=name,
            ticker=ticker,
            asset_type=asset_type,
            transaction_type=a.group("type"),
            transaction_date=tdate,
            notification_date=ndate,
            amount_low=low,
            amount_high=high,
            amount_text=squash(a.group("amount")),
            description=squash(" ".join(desc_lines)) or None,
        ))
    return report


def parse_house_ptr_pdf(data: bytes) -> ParsedReport:
    return parse_house_ptr_text(pdf_text(data))


def index_years(today: date, backfill_days: int) -> list[int]:
    """Index years covering the backfill window, oldest first."""
    start = today - timedelta(days=backfill_days)
    return list(range(start.year, today.year + 1))


# --- client -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class HouseIndex:
    """A year's PTR listing and the validators to send next time."""

    refs: list[HouseRef]
    etag: str | None
    last_modified: str | None
    not_modified: bool


def _check_pdf(response: httpx.Response) -> None:
    """An HTML interstitial or an empty 200 is the source's fault, not an unreadable PDF.

    Readers accept the header anywhere in the first 1024 bytes, so this does too.
    """
    if b"%PDF" not in response.content[:1024]:
        raise BadData(f"{SOURCE}: PTR body is not a PDF", source=SOURCE)


class HouseClient:
    """The House Clerk through the source guard. Errors are `SourceError`s."""

    def __init__(self, http: SourceClient) -> None:
        self.http = http

    async def fetch_index(
        self, year: int, *, etag: str | None = None, last_modified: str | None = None
    ) -> HouseIndex:
        """The year's index, or `not_modified` if the validators still hold.

        A year without an index yet raises `NotFound`.
        """
        headers = {}
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified
        refs: list[HouseRef] = []

        def read(response: httpx.Response) -> None:
            if response.status_code == 304:
                return
            try:
                refs[:] = read_index_zip(response.content, year)
            except PtrParseError as e:  # keep the reason: not a zip, no XML, not XML...
                raise PtrParseError(f"{SOURCE}: {e}", source=SOURCE) from None
            except Exception:  # zipfile and zlib raise many kinds on a damaged file
                raise PtrParseError("House index cannot be read", source=SOURCE) from None

        response = await self.http.get(
            index_url(year), headers=headers, pass_statuses={304}, validate=read
        )
        not_modified = response.status_code == 304
        return HouseIndex(
            refs=refs,
            etag=response.headers.get("ETag") or (etag if not_modified else None),
            last_modified=response.headers.get("Last-Modified")
            or (last_modified if not_modified else None),
            not_modified=not_modified,
        )

    async def fetch_ptr(self, url: str) -> ParsedReport:
        """A PTR PDF's rows; `readable=False` if there is no text to read."""
        # Before the request: a missing extra is not the source's doing.
        await asyncio.to_thread(_import_pypdf)
        response = await self.http.get(url, validate=_check_pdf)
        try:
            return await asyncio.to_thread(parse_house_ptr_pdf, response.content)
        except PtrParseError:
            return ParsedReport(readable=False)  # kept with its link as unparsed
