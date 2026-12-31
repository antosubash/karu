"""SQL queries list and detail handlers."""

from __future__ import annotations

from karu.errors import NotFoundError
from karu.web import Request, Response

from karu_monitor.pages import page
from karu_monitor.store import entries_in_batch, get_entry, list_entries, tags_for_entries


async def index(request: Request) -> Response:
    """List recorded SQL queries with optional slow, N+1, error, and text filters."""
    tag = request.query_params.get("tag", "").strip() or None
    search = request.query_params.get("q", "").strip() or None
    entries = await list_entries("query", tag=tag, search=search)
    tags = await tags_for_entries([e.id for e in entries])
    return await page(
        request,
        "queries/index",
        {
            "entries": entries,
            "tags_by_id": tags,
            "active_tag": tag or "",
            "search": search or "",
        },
        section="queries",
    )


async def show(request: Request) -> Response:
    """Show one recorded SQL query and link back to its parent request batch."""
    entry_id = request.path_value("id")
    entry = await get_entry(entry_id)
    if entry is None or entry.type != "query":
        raise NotFoundError("Recorded query not found.")
    batch_entries = await entries_in_batch(entry.batch_id)
    tags = await tags_for_entries([entry.id])
    parent_request = next((e for e in batch_entries if e.type == "request"), None)
    return await page(
        request,
        "queries/show",
        {
            "entry": entry,
            "entry_tags": tags.get(entry.id, []),
            "parent_request": parent_request,
        },
        section="queries",
    )
