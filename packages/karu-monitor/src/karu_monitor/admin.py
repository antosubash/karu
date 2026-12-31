"""Optional ``karu-admin`` integration: ``AdminPackage(pages=monitor_admin_pages(), ...)``.

This is the only module in ``karu-monitor`` that imports ``karu-admin``.
"""

from __future__ import annotations

from typing import Any

from karu.auth import Ability
from karu.i18n import gettext_noop
from karu.routing import Router
from karu.web import Request, Response

try:
    from karu_admin import AdminPages, page
except ModuleNotFoundError as exc:
    if exc.name != "karu_admin":
        raise
    raise ImportError(
        "karu_monitor.admin adds pages to the admin panel, which isn't installed: uv add karu-admin"
    ) from exc

from karu_monitor.aggregates import window_summary
from karu_monitor.rules import Rule
from karu_monitor.settings import MONITOR_RECORDING, MonitorConfig
from karu_monitor.store import overview_stats

__all__ = ["monitor_admin_pages"]


async def _admin_monitor_index(request: Request) -> Response:
    import karu
    from karu import settings as karu_settings
    from karu.web import html

    try:
        cfg = karu.services_of(MonitorConfig)
    except LookupError:
        return html(
            "<p>MonitorPackage is not registered in Options(packages=...).</p>",
            status=200,
        )

    if not cfg.enabled:
        return await page(
            "monitor::admin_summary",
            {
                "enabled": False,
                "monitor_path": cfg.path,
                "recording": False,
                "stats": None,
                "summary": None,
            },
        )

    recording = bool(await karu_settings.get(MONITOR_RECORDING))
    stats = await overview_stats()
    summary = await window_summary("24h")
    return await page(
        "monitor::admin_summary",
        {
            "enabled": True,
            "monitor_path": cfg.path,
            "recording": recording,
            "stats": stats,
            "summary": summary,
        },
    )


def _monitor_admin_routes(router: Router) -> None:
    router.get("/", _admin_monitor_index).name("index")


def monitor_admin_pages(
    *,
    name: str = "monitor",
    label: str = gettext_noop("Monitor"),
    can_view: Rule | Ability[Any] | None = None,
) -> tuple[AdminPages, ...]:
    """Return an ``AdminPages`` tuple linking the admin panel to ``karu-monitor``."""
    return (
        AdminPages(
            name=name,
            label=label,
            routes=_monitor_admin_routes,
            can_view=can_view,
        ),
    )
