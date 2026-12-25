"""Event listeners for the Karu starter application, listed in `app/bootstrap.py`.

`python main.py make:listener <Name> --event=<Event>` adds new pairs to this tuple.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.events.example_event import ExampleEvent
from app.listeners.log_example_event import log_example_event
from karu.event import ListenerRegistration

type ListenerEntry = (
    tuple[type, Callable[..., Any]] | tuple[type, Callable[..., Any], bool] | ListenerRegistration
)

LISTENERS: tuple[ListenerEntry, ...] = ((ExampleEvent, log_example_event),)

__all__ = ["LISTENERS"]
