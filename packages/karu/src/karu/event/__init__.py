"""Minimal in-process event dispatcher for Karu."""

from karu.event.dispatcher import (
    Dispatcher,
    Listener,
    ListenerRegistration,
    dispatch,
    has_listeners,
    muted,
)

__all__ = [
    "Dispatcher",
    "Listener",
    "ListenerRegistration",
    "dispatch",
    "has_listeners",
    "muted",
]
