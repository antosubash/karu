"""Overview dashboard handler for ``/monitor``."""

from __future__ import annotations

from karu.web import Request, Response

from karu_monitor.pages import page
from karu_monitor.store import overview_stats


async def index(request: Request) -> Response:
    """Render the monitor overview with summary counts and recent activity."""
    stats = await overview_stats()
    return await page(request, "overview", {"stats": stats}, section="overview")
