"""S&P 500 constituents from Wikipedia's "List of S&P 500 companies"."""

from html.parser import HTMLParser
from typing import Any

import httpx

from connectors.common.completeness import expect
from connectors.common.exceptions import BadData
from connectors.common.source_client import SourceClient
from connectors.sp500.models import Constituent

SOURCE = "wikipedia"
PAGE_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
TABLE_ID = "constituents"
MIN_CONSTITUENTS = 450
DEFAULT_USER_AGENT = "connectors/0.2 (+https://github.com/zivalx/collectors)"
# Text inside these is not part of a cell's value (footnote marks, inline CSS).
_IGNORED_TAGS = ("sup", "style")


class _ConstituentsTable(HTMLParser):
    """Collects the text of each `td` of each row of `table#constituents`."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        self._depth = 0  # tables open, counting from ours
        self._cell: list[str] | None = None
        self._ignored = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "table":
            if self._depth or dict(attrs).get("id") == TABLE_ID:
                self._depth += 1
        elif tag in _IGNORED_TAGS:
            self._ignored += 1
        elif self._depth == 1 and tag == "tr":
            self._cell, self._ignored = None, 0
            self.rows.append([])
        elif self._depth == 1 and tag in ("td", "th"):
            self._cell, self._ignored = None, 0
            # Header rows are all `th`, so they end up empty.
            if tag == "td" and self.rows:
                self._cell = []
                self.rows[-1].append("")

    def handle_endtag(self, tag: str) -> None:
        if tag == "table" and self._depth:
            self._depth -= 1
        elif tag in _IGNORED_TAGS:
            self._ignored = max(self._ignored - 1, 0)
        elif self._depth == 1 and tag in ("td", "th", "tr"):
            self._cell = None

    def handle_data(self, data: str) -> None:
        if self._depth == 1 and self._cell is not None and not self._ignored:
            self._cell.append(data)
            self.rows[-1][-1] = " ".join("".join(self._cell).split())


def parse_constituents_html(html: str) -> list[Constituent]:
    """The rows of `table#constituents`; empty if the page has no such table."""
    table = _ConstituentsTable()
    table.feed(html)
    table.close()
    constituents = []
    for cells in table.rows:
        if len(cells) < 2 or not cells[0] or not cells[1]:
            continue
        sector = cells[2] if len(cells) > 2 else ""
        constituents.append(
            Constituent(
                symbol=cells[0].replace(".", "-"),
                wiki_symbol=cells[0],
                name=cells[1],
                sector=sector or None,
            )
        )
    return constituents


def _build_http(**overrides: Any) -> SourceClient:
    """The connector's SourceClient. `overrides` are for test doubles."""
    return SourceClient(SOURCE, **{"per_second": 1.0, **overrides})


async def fetch_sp500_constituents(
    *, http: SourceClient | None = None, user_agent: str = DEFAULT_USER_AGENT
) -> list[Constituent]:
    """The current constituents. `Incomplete` if the table is suspiciously short.

    A `http` passed in is the caller's to close.
    """
    rows: list[Constituent] = []

    def validate(response: httpx.Response) -> None:
        try:
            rows[:] = parse_constituents_html(response.text)
        except (AssertionError, ValueError):  # HTMLParser on some bad markup
            pass
        if not rows:
            raise BadData(f"{SOURCE}: no constituents table", source=SOURCE)

    client = _build_http() if http is None else http
    try:
        await client.get(PAGE_URL, headers={"User-Agent": user_agent}, validate=validate)
    finally:
        if http is None:
            await client.aclose()
    expect(rows, min_count=MIN_CONSTITUENTS, source=SOURCE)
    return rows
