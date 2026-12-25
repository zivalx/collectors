"""Yahoo's quoting conventions: minor currency units, yield indices, symbols."""

from collections.abc import Mapping
from types import MappingProxyType

_EXACT: dict[str, tuple[str, float]] = {
    "ILA": ("ILS", 0.01),
    "GBp": ("GBP", 0.01),
    "GBX": ("GBP", 0.01),
    "ZAc": ("ZAR", 0.01),
}
# Case-insensitive fallback; deliberately excludes "GBP" (a major unit).
_FALLBACK: dict[str, tuple[str, float]] = {
    "GBX": ("GBP", 0.01),
    "ILA": ("ILS", 0.01),
    "ZAC": ("ZAR", 0.01),
}

# Treasury yield indices that Yahoo quotes at ten times the yield in percent.
YIELD_SCALES: Mapping[str, float] = MappingProxyType({"^TNX": 0.1, "^TYX": 0.1})


def normalize_quote_currency(code: str | None) -> tuple[str | None, float]:
    """(major currency code, unit factor). Blank or None gives (None, 1.0)."""
    code = (code or "").strip()
    if not code:
        return None, 1.0
    if code in _EXACT:
        return _EXACT[code]
    return _FALLBACK.get(code.upper(), (code.upper(), 1.0))


def value_scale(symbol: str) -> float:
    """What the symbol's raw values are multiplied by, apart from the currency unit."""
    return YIELD_SCALES.get(symbol.upper(), 1.0)


def yahoo_symbol(symbol: str, asset_type: str) -> str:
    """The symbol as Yahoo knows it: crypto is quoted against USD."""
    symbol = symbol.upper()
    if asset_type == "crypto" and "-" not in symbol:
        return f"{symbol}-USD"
    return symbol
