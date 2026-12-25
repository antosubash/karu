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
        "builder_path": _builder_path(),
        "added_pages": added,
    }


def _builder_path() -> str:
    """Return the address of the page builder, or nothing if the app doesn't have it.

    It is another package, so only its routes tell. An app can have a ``pages.index`` of its
    own, but hardly the builder's synced blocks too.
    """
    urls = require_app("karu_admin").urls
    try:
        urls.route_path("pages.synced_blocks.index")
        return urls.route_path("pages.index")
    except KeyError:  # no such route, or one that needs parameters we don't have
        return ""
