"""Refuse a suspiciously short answer instead of passing it on as complete."""

import math
from collections.abc import Sequence
from typing import TypeVar

from .exceptions import Incomplete

T = TypeVar("T")


def expect(
    rows: Sequence[T],
    *,
    min_count: int | None = None,
    min_fraction_of: int | None = None,
    fraction: float = 0.9,
    source: str | None = None,
    what: str = "rows",
) -> Sequence[T]:
    """`rows` unchanged, or `Incomplete` if there are fewer than required."""
    required = min_count or 0
    if min_fraction_of is not None:
        # Rounded first: 0.07 * 100 is 7.000000000000001, which must not need 8.
        required = max(required, math.ceil(round(fraction * min_fraction_of, 9)))
    if len(rows) >= required:
        return rows
    prefix = f"{source}: " if source else ""
    raise Incomplete(
        f"{prefix}got {len(rows)} {what}, required {required}",
        got=len(rows),
        required=required,
        source=source,
    )
