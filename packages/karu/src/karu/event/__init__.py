"""In-process event dispatcher with queued listener hook for Karu."""

from karu.event.dispatcher import (
    Dispatcher,
    InterceptorFn,
    Listener,
    ListenerRegistration,
    QueueDispatchFn,
    dispatch,
    has_listeners,
    muted,
)

__all__ = [
    "Dispatcher",
    "InterceptorFn",
    "Listener",
    "ListenerRegistration",
    "QueueDispatchFn",
    "dispatch",
    "has_listeners",
    "muted",
]
