"""What the handlers need, read once at startup."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from karu.auth import Ability

from karu_admin.resources import Section


@dataclass(frozen=True, slots=True)
class Settings:
    """Read it in a handler with ``services_of(Settings)``."""

    can_enter: Ability[Any]
    """Who may use the panel. It is asked on every request."""

    can_operate: Ability[Any]
    """Who may see and use the pages about the running app, such as the failed jobs."""

    sections: Mapping[str, Section]
    """The models that the panel shows, by the name in their address."""
