"""Grouped exceptions list and stack-trace detail handlers."""

from __future__ import annotations

from karu.errors import NotFoundError
from karu.web import Request, Response

from karu_monitor.pages import page
from karu_monitor.store import (
    entries_in_batch,
    get_entry,
    list_exception_groups,
    tags_for_entries,
)


async def index(request: Request) -> Response:
    """List recorded exceptions grouped by ``family_hash``."""
    groups = await list_exception_groups()
    return await page(
        request,
        "exceptions/index",
        {"groups": groups},
        section="exceptions",
    )


async def show(request: Request) -> Response:
    """Show one recorded exception with scrubbed stack frames and parent request link."""
    entry_id = request.path_value("id")
    entry = await get_entry(entry_id)
    if entry is None or entry.type != "exception":
        raise NotFoundError("Recorded exception not found.")
    batch_entries = await entries_in_batch(entry.batch_id)
    tags = await tags_for_entries([entry.id])
    parent_request = next((e for e in batch_entries if e.type == "request"), None)
    return await page(
        request,
        "exceptions/show",
        {
            "entry": entry,
            "entry_tags": tags.get(entry.id, []),
            "parent_request": parent_request,
        },
        section="exceptions",
    )
