"""What the handlers need, read once at startup."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from karu.auth import Ability


@dataclass(frozen=True, slots=True)
class Settings:
    """Read it in a handler with ``services_of(Settings)``."""

    can_enter: Ability[Any]
    """Who may use the panel. It is asked on every request."""
