"""Event listeners for the Karu starter application, listed in `app/bootstrap.py`.

Add an `(Event, listener)` pair here for each listener you write.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.events.example import ExampleEvent
from app.listeners.example import handle_example

LISTENERS: tuple[tuple[type, Callable[..., Any]], ...] = ((ExampleEvent, handle_example),)

__all__ = ["LISTENERS"]
