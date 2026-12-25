"""Authenticated read-only preview of any stored page snapshot before restoring."""

from __future__ import annotations

from karu import db
from karu.db import NotFoundError
from karu.web import Request, Response

from karu_pages.models import PageSnapshot
from karu_pages.renderer import render_snapshot_preview


async def show(request: Request) -> Response:
    """Render a stored ``PageSnapshot`` in preview mode so editors can inspect before restoring."""
    try:
        snapshot_id = request.path_int("snapshot")
    except ValueError as exc:
        raise NotFoundError("Snapshot was not found.") from exc
    if snapshot_id < 1 or snapshot_id > (1 << 63) - 1:
        raise NotFoundError("Snapshot was not found.")

    async with db.session(read_only=True) as session:
        snapshot = await session.get(PageSnapshot, snapshot_id)
    if snapshot is None:
        raise NotFoundError("Snapshot was not found.")

    return await render_snapshot_preview(snapshot)
