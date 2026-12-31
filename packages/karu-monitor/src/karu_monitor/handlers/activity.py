"""Unified activity feed handler for jobs, schedules, workflows, auth, logs, and models."""

from __future__ import annotations

from karu.errors import NotFoundError
from karu.web import Request, Response

from karu_monitor.pages import page
from karu_monitor.store import (
    entries_in_batch,
    get_entry,
    list_activity,
    tags_for_entries,
)

ACTIVITY_TYPES: tuple[tuple[str, str], ...] = (
    ("job", "Jobs"),
    ("schedule", "Schedule"),
    ("workflow", "Workflows"),
    ("auth", "Auth"),
    ("log", "Logs"),
    ("model", "Models"),
    ("http_client", "HTTP Client"),
    ("mail", "Mail"),
    ("cache", "Cache"),
    ("command", "Commands"),
    ("broadcast", "Broadcasts"),
)
_ALL_TYPE_KEYS = tuple(k for k, _ in ACTIVITY_TYPES)


async def index(request: Request) -> Response:
    """List recorded subsystem activity with optional type and search filters."""
    selected_type = request.query_params.get("type", "").strip().lower()
    active_type = selected_type if selected_type in _ALL_TYPE_KEYS else ""
    search = request.query_params.get("q", "").strip() or None
    types = (active_type,) if active_type else _ALL_TYPE_KEYS
    entries = await list_activity(types, search=search)
    return await page(
        request,
        "activity/index",
        {
            "entries": entries,
            "activity_types": ACTIVITY_TYPES,
            "active_type": active_type,
            "search": search or "",
        },
        section="activity",
    )


async def show(request: Request) -> Response:
    """Show one subsystem activity entry and link to its parent request batch if present."""
    entry_id = request.path_value("id")
    entry = await get_entry(entry_id)
    if entry is None or entry.type not in _ALL_TYPE_KEYS:
        raise NotFoundError("Recorded activity entry not found.")
    batch_entries = await entries_in_batch(entry.batch_id)
    tags = await tags_for_entries([entry.id])
    parent_request = next((e for e in batch_entries if e.type == "request"), None)
    return await page(
        request,
        "activity/show",
        {
            "entry": entry,
            "entry_tags": tags.get(entry.id, []),
            "parent_request": parent_request,
        },
        section="activity",
    )
