"""Overview dashboard handler for ``/monitor`` (Pulse-style health + recent activity)."""

from __future__ import annotations

from karu.web import Request, Response

from karu_monitor.aggregates import WINDOWS, window_summary
from karu_monitor.pages import page
from karu_monitor.store import overview_stats


async def index(request: Request) -> Response:
    """Render the monitor overview with time-windowed aggregates and recent activity."""
    raw_window = request.query_params.get("window", "1h").strip().lower()
    active_window = raw_window if raw_window in WINDOWS else "1h"
    summary = await window_summary(active_window)
    stats = await overview_stats()
    return await page(
        request,
        "overview",
        {
            "stats": stats,
            "summary": summary,
            "windows": tuple(WINDOWS.keys()),
            "active_window": active_window,
        },
        section="overview",
    )
