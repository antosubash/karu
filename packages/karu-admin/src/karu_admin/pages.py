"""The frame around every page for someone who is signed in."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from karu import services_of
from karu.auth import allows
from karu.view import view
from karu.web import Response

from karu_admin.settings import Settings


async def page(template: str, data: Mapping[str, Any], *, status: int = 200) -> Response:
    """Render ``admin::<template>`` with a menu of what the user may see."""
    sections = services_of(Settings).sections.values()
    menu = [section for section in sections if await allows(section.can_view)]
    return view(f"admin::{template}", {**data, "menu": menu}, status=status)
