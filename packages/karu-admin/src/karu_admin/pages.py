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
    app, settings = require_app("karu_admin"), services_of(Settings)
    menu = [section for section in settings.sections.values() if await allows(section.can_view)]
    can_operate = await allows(settings.can_operate)
    frame = {
        "menu": menu,
        "can_operate": can_operate,
        "has_workflows": bool(app.workflows.registered_workflows()),
        "has_features": bool(app.features.defined_names()),
        "builder_path": _builder_path(),
    }
    return view(f"admin::{template}", {**data, **frame}, status=status)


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
