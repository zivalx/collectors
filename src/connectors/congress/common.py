"""Row shape shared by both chambers, and the small normalisers both parsers use."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime

HOUSE = "house"
SENATE = "senate"

# Owner codes as the House prints them; the Senate's words map onto them.
OWNER_SELF = "self"
OWNER_CODES = ("SP", "JT", "DC")
OWNER_LABELS = {"self": "Self", "SP": "Spouse", "JT": "Joint", "DC": "Child"}

# Transaction types (House codes).
PURCHASE = "P"
SALE = "S"
SALE_PARTIAL = "S (partial)"
EXCHANGE = "E"
TYPE_LABELS = {PURCHASE: "Purchase", SALE: "Sale", SALE_PARTIAL: "Sale (partial)", EXCHANGE: "Exchange"}

# Asset types that can carry a stock signal (unknown counts: the ticker decides). Options are stored
# but never signal: a bought put is bearish and the option side is not reliably parsed.
EQUITY_ASSET_TYPES = frozenset({"ST", "EF", "OT", None})

_TICKER = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")
_MONEY = re.compile(r"\$\s*([\d,]+(?:\.\d+)?)")


@dataclass(frozen=True)
class TradeRow:
    row_index: int
    owner: str  # self | SP | JT | DC
    asset_name: str
    ticker: str | None
    asset_type: str | None  # House code (ST, OP, GS, ...) or None
    transaction_type: str  # P | S | S (partial) | E
    transaction_date: date | None
    notification_date: date | None
    amount_low: float | None
    amount_high: float | None  # None: "Over $X"
    amount_text: str
    cap_gains: bool | None = None
    description: str | None = None


@dataclass
class ParsedReport:
    """`readable=False`: no text to read (a scanned paper filing); stored as `unparsed`."""

    rows: list[TradeRow] = field(default_factory=list)
    skipped_rows: int = 0
    readable: bool = True


def parse_amount(text: str | None) -> tuple[float | None, float | None]:
    """'$15,001 - $50,000' -> (15001, 50000); 'Over $50,000,000' -> (50000000, None)."""
    if not text:
        return None, None
    values = [float(m.replace(",", "")) for m in _MONEY.findall(text)]
    if not values:
        return None, None
    if re.search(r"(?i)\bover\b", text):
        return values[0], None
    if len(values) == 1:
        return values[0], values[0]
    return values[0], values[1]


def parse_us_date(text: str | None) -> date | None:
    """MM/DD/YYYY (leading zeros optional); None when absent or invalid."""
    if not text:
        return None
    try:
        return datetime.strptime(text.strip(), "%m/%d/%Y").date()
    except ValueError:
        return None


def clean_ticker(value: str | None) -> str | None:
    if not value:
        return None
    t = value.strip().upper()
    return t if _TICKER.match(t) else None


def squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def is_qualifying_type(asset_type: str | None) -> bool:
    return asset_type in EQUITY_ASSET_TYPES
