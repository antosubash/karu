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
    }
    return view(f"admin::{template}", {**data, **frame}, status=status)
