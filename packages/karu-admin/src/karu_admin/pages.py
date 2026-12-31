"""The frame around every page for someone who is signed in."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from karu import require_app, services_of
from karu.auth import allows
from karu.view import view
from karu.web import Response

from karu_admin.settings import Settings


async def page(template: str, data: Mapping[str, Any], *, status: int = 200) -> Response:
    """Render ``admin::<template>`` with a menu of what the user may see."""
    return await render(f"admin::{template}", data, status=status)


async def render(template: str, data: Mapping[str, Any], *, status: int) -> Response:
    """Render any template that extends ``admin::layout``, with what the layout needs."""
    return view(template, {**data, **await frame()}, status=status)


async def frame() -> dict[str, Any]:
    """Return what the layout needs, such as the menu of what the user may see."""
    app, settings = require_app("karu_admin"), services_of(Settings)
    menu = [section for section in settings.sections.values() if await allows(section.can_view)]
    can_operate = await allows(settings.can_operate)
    root = app.urls.route_path("admin.dashboard").rstrip("/")
    added = [
        {"name": name, "label": one.label, "url": f"{root}/{name}"}
        for name, one in settings.pages.items()
        if await allows(one.can_view)
    ]
    return {
        "menu": menu,
        "can_operate": can_operate,
        "has_workflows": bool(app.workflows.registered_workflows()),
        "has_features": bool(app.features.defined_names()),
        "has_settings": bool(app.settings.defined_keys()),
        "has_audit": app.audit.is_enabled(),
        "builder_path": _package_path("pages.index", "pages.synced_blocks.index"),
        "studio_path": _package_path("content.index", "content.session.show"),
        "added_pages": added,
    }


def _package_path(start: str, proof: str) -> str:
    """Return the address of another package's first page, or nothing if the app lacks it.

    Only its routes tell. An app can have a route named ``start`` of its own, but hardly the
    package's ``proof`` route too.
    """
    urls = require_app("karu_admin").urls
    try:
        urls.route_path(proof)
        return urls.route_path(start)
    except KeyError:  # no such route, or one that needs parameters we don't have
        return ""
