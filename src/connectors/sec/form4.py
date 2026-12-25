"""Parse an SEC Form 4 (or 4/A) ownership XML document.

Only non-derivative transactions are returned (holdings rows and the derivative table are
ignored). A row that cannot be read (no transaction code) is skipped and counted, never raised.
Numbers that are missing, footnote-only or not numeric come back as None.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date

from connectors.common.exceptions import BadData

_TRUE = {"1", "true", "yes", "y"}
_SYMBOL_PLACEHOLDERS = {"", "NONE", "N/A", "NA", "NULL", "-"}
_PLAN_FOOTNOTE = re.compile(r"10b5\s*[-‐–]\s*1", re.IGNORECASE)
_MAX_BYTES = 5_000_000


class Form4ParseError(BadData):
    """Not a readable ownership document."""


@dataclass(frozen=True)
class Owner:
    cik: str
    name: str
    is_director: bool = False
    is_officer: bool = False
    is_ten_percent_owner: bool = False
    is_other: bool = False
    officer_title: str | None = None


@dataclass(frozen=True)
class Relationship:
    is_director: bool
    is_officer: bool
    is_ten_percent_owner: bool
    is_other: bool
    officer_title: str | None


@dataclass(frozen=True)
class Form4Transaction:
    row_index: int
    security_title: str | None
    transaction_date: date | None
    code: str
    shares: float | None
    price: float | None
    acquired_disposed: str | None
    shares_owned_after: float | None
    direct_indirect: str | None
    is_10b5_1: bool | None


@dataclass(frozen=True)
class Form4Filing:
    document_type: str
    issuer_cik: str
    issuer_name: str | None
    symbol: str | None
    owners: list[Owner]
    transactions: list[Form4Transaction] = field(default_factory=list)
    skipped_rows: int = 0

    @property
    def is_amendment(self) -> bool:
        return self.document_type.upper().endswith("/A")

    @property
    def relationship(self) -> Relationship:
        """Union of the joint filers' relationships (a joint filing is one disclosure)."""
        title = next((o.officer_title for o in self.owners if o.officer_title), None)
        return Relationship(
            is_director=any(o.is_director for o in self.owners),
            is_officer=any(o.is_officer for o in self.owners),
            is_ten_percent_owner=any(o.is_ten_percent_owner for o in self.owners),
            is_other=any(o.is_other for o in self.owners),
            officer_title=title,
        )


def _text(node: ET.Element | None, path: str) -> str | None:
    if node is None:
        return None
    found = node.find(path)
    if found is None or found.text is None:
        return None
    value = found.text.strip()
    return value or None


def _flag(node: ET.Element | None, path: str) -> bool:
    return (_text(node, path) or "").lower() in _TRUE


def _number(node: ET.Element, path: str) -> float | None:
    raw = _text(node, path)
    if raw is None:
        return None
    try:
        return float(raw.replace(",", ""))
    except ValueError:
        return None


def _date(node: ET.Element, path: str) -> date | None:
    raw = _text(node, path)
    if raw is None:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def _owner(node: ET.Element) -> Owner:
    rel = node.find("reportingOwnerRelationship")
    return Owner(
        cik=_text(node, "reportingOwnerId/rptOwnerCik") or "",
        name=_text(node, "reportingOwnerId/rptOwnerName") or "",
        is_director=_flag(rel, "isDirector"),
        is_officer=_flag(rel, "isOfficer"),
        is_ten_percent_owner=_flag(rel, "isTenPercentOwner"),
        is_other=_flag(rel, "isOther"),
        officer_title=_text(rel, "officerTitle"),
    )


def _symbol(raw: str | None) -> str | None:
    value = (raw or "").strip().upper()
    return None if value in _SYMBOL_PLACEHOLDERS else value


def _load(xml: bytes | str) -> ET.Element:
    data = xml.encode() if isinstance(xml, str) else xml
    if not data or len(data) > _MAX_BYTES:
        raise Form4ParseError("empty or oversized document")
    # SEC ownership XML never declares a DTD; refusing one rules out entity-expansion tricks.
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise Form4ParseError("document type declarations are not accepted")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        raise Form4ParseError("not well-formed XML") from e
    if root.tag != "ownershipDocument":
        raise Form4ParseError("not an ownership document")
    return root


def parse_form4(xml: bytes | str) -> Form4Filing:
    root = _load(xml)
    issuer = root.find("issuer")
    issuer_cik = _text(issuer, "issuerCik")
    if not issuer_cik:
        raise Form4ParseError("no issuer CIK")

    plan_flag = root.find("aff10b5One")
    doc_plan: bool | None = None
    if plan_flag is not None:
        doc_plan = (plan_flag.text or "").strip().lower() in _TRUE
    plan_footnotes = {
        fn.get("id")
        for fn in root.findall("footnotes/footnote")
        if fn.get("id") and _PLAN_FOOTNOTE.search("".join(fn.itertext()))
    }

    transactions: list[Form4Transaction] = []
    skipped = 0
    for index, row in enumerate(root.findall("nonDerivativeTable/nonDerivativeTransaction")):
        code = (_text(row, "transactionCoding/transactionCode") or "").upper()
        if not code:
            skipped += 1
            continue
        row_footnotes = {fid.get("id") for fid in row.iter("footnoteId")}
        if doc_plan:
            is_plan: bool | None = True
        elif row_footnotes & plan_footnotes:
            is_plan = True
        else:
            is_plan = doc_plan  # False when the filing has the checkbox, else unknown
        ad = (_text(row, "transactionAmounts/transactionAcquiredDisposedCode/value") or "").upper()
        di = (_text(row, "ownershipNature/directOrIndirectOwnership/value") or "").upper()
        transactions.append(
            Form4Transaction(
                row_index=index,
                security_title=_text(row, "securityTitle/value"),
                transaction_date=_date(row, "transactionDate/value"),
                code=code,
                shares=_number(row, "transactionAmounts/transactionShares/value"),
                price=_number(row, "transactionAmounts/transactionPricePerShare/value"),
                acquired_disposed=ad if ad in ("A", "D") else None,
                shares_owned_after=_number(
                    row, "postTransactionAmounts/sharesOwnedFollowingTransaction/value"
                ),
                direct_indirect=di if di in ("D", "I") else None,
                is_10b5_1=is_plan,
            )
        )

    return Form4Filing(
        document_type=_text(root, "documentType") or "4",
        issuer_cik=issuer_cik,
        issuer_name=_text(issuer, "issuerName"),
        symbol=_symbol(_text(issuer, "issuerTradingSymbol")),
        owners=[_owner(o) for o in root.findall("reportingOwner")],
        transactions=transactions,
        skipped_rows=skipped,
    )
