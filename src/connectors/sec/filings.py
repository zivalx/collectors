"""A company's recent filings, through edgartools (the `sec` extra)."""

import asyncio
from typing import Any

import httpx

from connectors.common.classify import error_for_response
from connectors.common.exceptions import BadData, InvalidConfigError, RateLimited, SourceError
from connectors.common.guard import guarded
from connectors.sec.models import FilingSummary

SOURCE = "sec"


def _import_edgar() -> Any:
    try:
        import edgar
    except ImportError:
        raise InvalidConfigError("install connectors[sec]") from None
    return edgar


def _edgar_recent_filings(symbol: str, identity: str, limit: int) -> list[dict[str, Any]]:
    """The blocking edgartools calls."""
    edgar = _import_edgar()
    edgar.set_identity(identity)
    filings = edgar.Company(symbol).get_filings().latest(limit)
    if filings is None:
        return []
    if not hasattr(filings, "__iter__"):  # `latest` gives a lone filing bare
        filings = [filings]
    return [
        {
            "form": filing.form,
            "filed": filing.filing_date.isoformat() if filing.filing_date else None,
            "description": str(filing.description) if hasattr(filing, "description") else "",
            "accession_no": str(filing.accession_no) if hasattr(filing, "accession_no") else "",
        }
        for filing in filings
    ]


def _classify(exc: BaseException) -> SourceError | None:
    """edgartools lets httpx's status errors through."""
    if isinstance(exc, httpx.HTTPStatusError):
        return error_for_response(exc.response, source=SOURCE, status_map={403: RateLimited})
    return None


async def recent_filings(symbol: str, *, identity: str, limit: int = 20) -> list[FilingSummary]:
    """The company's latest filings. Errors are `SourceError`s, never an empty list."""
    if not (identity or "").strip():
        raise InvalidConfigError("SEC requests need an EDGAR identity")
    # Before the guard: a missing extra is not the source's doing. Off the loop, as it is slow.
    await asyncio.to_thread(_import_edgar)

    async def call() -> list[FilingSummary]:
        rows = await asyncio.to_thread(_edgar_recent_filings, symbol, identity, limit)
        try:
            return [FilingSummary(**row) for row in rows]
        except (TypeError, ValueError):
            raise BadData(f"{SOURCE}: unexpected filing", source=SOURCE) from None

    return await guarded(SOURCE, call, classify=_classify)
