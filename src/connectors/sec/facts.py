"""Parse `data.sec.gov` company facts and submissions.

The parsers take the response bytes, so JSON decoding can run off the event loop and
numbers stay `Decimal`, exactly as sent. A payload of the wrong shape raises one of the
usual shape errors. A row that cannot be read is skipped. Over 3 of them that are also
over 1% of the rows read are `BadData`, and so is a list with no readable row.
"""

import json
import logging
import re
from collections.abc import Callable, Collection, Iterable
from datetime import date, datetime
from decimal import Decimal
from typing import Any, TypeVar

from connectors.common.exceptions import BadData
from connectors.sec.models import CompanyRecord, Fact, FilingRow

logger = logging.getLogger(__name__)

T = TypeVar("T")

DATA_SOURCE = "sec_data"
MAX_MALFORMED = 0.01
ALWAYS_TOLERATED = 3  # so that a short list does not fail on one bad row
_FILING_COLUMNS = (
    "accessionNumber",
    "form",
    "filingDate",
    "acceptanceDateTime",
    "reportDate",
)
# The name goes into a URL, so it may only be a plain file name.
_PAGE_NAME = re.compile(r"[A-Za-z0-9_-]+\.json")


def _load(content: bytes) -> Any:
    return json.loads(content, parse_float=Decimal)


def _text(value: Any) -> str | None:
    """A string, or None for a missing or empty one."""
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise TypeError("not a string")
    return value


def _required(value: Any) -> str:
    text = _text(value)
    if text is None:
        raise ValueError("empty")
    return text


def _read_rows(rows: Iterable[Any], read: Callable[[Any], T]) -> list[T]:
    """`read` of each row, leaving out the few it cannot read."""
    good: list[T] = []
    total = 0
    for row in rows:
        total += 1
        try:
            good.append(read(row))
        except (AttributeError, KeyError, TypeError, ValueError):
            pass
    malformed = total - len(good)
    none_readable = malformed and not good
    if none_readable or malformed > max(ALWAYS_TOLERATED, total * MAX_MALFORMED):
        raise BadData(
            f"{DATA_SOURCE}: {malformed} of {total} rows are malformed", source=DATA_SOURCE
        )
    if malformed:
        logger.info("source_skipped_rows source=%s count=%d", DATA_SOURCE, malformed)
    return good


def _fact(item: tuple[str, str, str, Any]) -> Fact:
    taxonomy, tag, unit, row = item
    value = row["val"]
    # NaN and Infinity decode to float, so they are refused here too.
    if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
        raise TypeError("val is not a number")
    return Fact(
        taxonomy=taxonomy,
        tag=tag,
        unit=unit,
        start=date.fromisoformat(row["start"]) if "start" in row else None,
        end=date.fromisoformat(row["end"]),
        value=Decimal(value),
        accession_no=_required(row["accn"]),
        form=_required(row["form"]),
        filed=date.fromisoformat(row["filed"]),
    )


def tag_set(tags: Collection[str] | None) -> frozenset[str] | None:
    """`tags` as a set. One string is refused: it would be read letter by letter."""
    if isinstance(tags, (str, bytes)):
        raise TypeError("tags must be a collection of tag names, not one string")
    return None if tags is None else frozenset(tags)


def parse_company_facts(content: bytes, tags: Collection[str] | None) -> list[Fact]:
    """Every figure in the payload, or those of `tags` in any taxonomy."""
    wanted = tag_set(tags)

    def rows() -> Iterable[tuple[str, str, str, Any]]:
        for taxonomy, by_tag in _load(content)["facts"].items():
            for tag, body in by_tag.items():
                if wanted is not None and tag not in wanted:
                    continue
                for unit, items in body["units"].items():
                    if not isinstance(items, list):
                        raise TypeError("unit is not a list")
                    for row in items:
                        yield taxonomy, tag, unit, row

    return _read_rows(rows(), _fact)


def _filing(values: tuple[Any, ...]) -> FilingRow:
    accession_no, form, filed, accepted_at, period_end = values
    accepted_at, period_end = _text(accepted_at), _text(period_end)
    return FilingRow(
        accession_no=_required(accession_no),
        form=_required(form),
        filed=date.fromisoformat(filed),
        # Python 3.10 does not read a trailing Z.
        accepted_at=(
            None
            if accepted_at is None
            else datetime.fromisoformat(accepted_at.replace("Z", "+00:00"))
        ),
        period_end=None if period_end is None else date.fromisoformat(period_end),
    )


def _filings(columns: Any) -> list[FilingRow]:
    """The filings of a block of columns, one list per field."""
    if not all(isinstance(column, list) for column in columns.values()):
        raise TypeError("a column is not a list")
    if len({len(column) for column in columns.values()}) > 1:
        raise ValueError("columns of unequal length")
    return _read_rows(zip(*(columns[name] for name in _FILING_COLUMNS)), _filing)


def parse_filing_page(content: bytes) -> list[FilingRow]:
    """An older page of submissions: the columns at the top level."""
    return _filings(_load(content))


def parse_submissions(content: bytes, older: bool) -> tuple[CompanyRecord, list[str]]:
    """The company with its recent filings, and with `older` the older pages' names."""
    data = _load(content)
    filings = data["filings"]
    pages = [page["name"] for page in filings.get("files") or []] if older else []
    if not all(_PAGE_NAME.fullmatch(name) for name in pages):
        raise ValueError("unexpected page name")
    tickers = data.get("tickers") or []
    if not isinstance(tickers, list):
        raise TypeError("tickers is not a list")
    record = CompanyRecord(
        cik=int(data["cik"]),
        name=_required(data["name"]),
        sic=_text(data.get("sic")),
        sic_description=_text(data.get("sicDescription")),
        fiscal_year_end=_text(data.get("fiscalYearEnd")),
        entity_type=_text(data.get("entityType")),
        tickers=tuple(tickers),
        filings=tuple(_filings(filings["recent"])),
    )
    return record, pages
