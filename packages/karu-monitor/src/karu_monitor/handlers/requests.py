"""HTTP requests list and correlated batch detail handlers."""

from __future__ import annotations

from karu.errors import NotFoundError
from karu.web import Request, Response

from karu_monitor.pages import page
from karu_monitor.store import entries_in_batch, get_entry, list_entries, tags_for_entries


async def index(request: Request) -> Response:
    """List recorded HTTP requests with optional tag, status, and text filters."""
    tag = request.query_params.get("tag", "").strip() or None
    status_filter = request.query_params.get("status", "").strip() or None
    search = request.query_params.get("q", "").strip() or None
    entries = await list_entries("request", tag=tag, status=status_filter, search=search)
    tags = await tags_for_entries([e.id for e in entries])
    return await page(
        request,
        "requests/index",
        {
            "entries": entries,
            "tags_by_id": tags,
            "active_tag": tag or "",
            "active_status": status_filter or "",
            "search": search or "",
        },
        section="requests",
    )


async def show(request: Request) -> Response:
    """Show one recorded HTTP request together with all correlated queries and exceptions."""
    entry_id = request.path_value("id")
    entry = await get_entry(entry_id)
    if entry is None or entry.type != "request":
        raise NotFoundError("Recorded request not found.")
    batch_entries = await entries_in_batch(entry.batch_id)
    tags = await tags_for_entries([e.id for e in batch_entries])
    queries = [e for e in batch_entries if e.type == "query"]
    exceptions = [e for e in batch_entries if e.type == "exception"]
    return await page(
        request,
        "requests/show",
        {
            "entry": entry,
            "entry_tags": tags.get(entry.id, []),
            "queries": queries,
            "exceptions": exceptions,
            "tags_by_id": tags,
        },
        section="requests",
    )
