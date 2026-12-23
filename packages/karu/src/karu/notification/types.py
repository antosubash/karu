"""Core notification protocols, base class, ShouldQueue marker, and route resolution."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from karu._internal.errors import KaruError

__all__ = [
    "Notifiable",
    "Notification",
    "NotificationChannel",
    "NotificationError",
    "SentNotification",
    "ShouldQueue",
    "resolve_route",
]


class NotificationError(KaruError):
    """Raised when notification routing, channel resolution, or delivery fails."""


@runtime_checkable
class Notifiable(Protocol):
    """Protocol implemented by entities that can receive notifications."""

    def route_notification_for(self, channel: str) -> Any: ...


def resolve_route(notifiable: Any, channel: str) -> Any:
    """Resolve the destination route for ``channel`` on ``notifiable``.

    Calls ``notifiable.route_notification_for(channel)`` when present; if that is
    absent or returns ``None``, falls back to conventional attributes (``email``,
    ``phone``, ``slack_channel``, ``id``).
    """
    router = getattr(notifiable, "route_notification_for", None)
    if callable(router):
        routed = router(channel)
        if routed is not None:
            return routed

    if isinstance(notifiable, Mapping):
        if channel == "mail":
            return notifiable.get("email")
        if channel == "sms":
            return notifiable.get("phone")
        if channel == "slack":
            return notifiable.get("slack_channel")
        if channel == "database":
            return notifiable.get("id")
        if channel == "broadcast":
            uid = notifiable.get("id")
            return f"private-users.{uid}" if uid is not None else None
        return None

    if channel == "mail":
        return getattr(notifiable, "email", None)
    if channel == "sms":
        return getattr(notifiable, "phone", None)
    if channel == "slack":
        return getattr(notifiable, "slack_channel", None)
    if channel == "database":
        route_key = getattr(notifiable, "route_key", None)
        if callable(route_key):
            return route_key()
        return getattr(notifiable, "id", None)
    if channel == "broadcast":
        route_key = getattr(notifiable, "route_key", None)
        uid = route_key() if callable(route_key) else getattr(notifiable, "id", None)
        return f"private-users.{uid}" if uid is not None else None
    return None


class Notification:
    """Base class for multi-channel notifications."""

    def via(self, notifiable: Any) -> Sequence[str]:
        """Return the ordered channel names this notification should be delivered to."""
        _ = notifiable
        return ()

    def to_mail(self, notifiable: Any) -> Any:
        raise NotImplementedError(f"{type(self).__qualname__} does not implement to_mail().")

    def to_database(self, notifiable: Any) -> dict[str, Any]:
        raise NotImplementedError(f"{type(self).__qualname__} does not implement to_database().")

    def to_broadcast(self, notifiable: Any) -> dict[str, Any]:
        raise NotImplementedError(f"{type(self).__qualname__} does not implement to_broadcast().")

    def to_sms(self, notifiable: Any) -> Any:
        raise NotImplementedError(f"{type(self).__qualname__} does not implement to_sms().")

    def to_slack(self, notifiable: Any) -> Any:
        raise NotImplementedError(f"{type(self).__qualname__} does not implement to_slack().")

    def broadcast_as(self) -> str:
        """Return the broadcast event name for this notification."""
        return type(self).__name__

    def database_type(self) -> str:
        """Return the persisted ``type`` identifier for the ``notifications`` table."""
        cls = type(self)
        return f"{cls.__module__}.{cls.__qualname__}"


class ShouldQueue:
    """Marker mixin indicating a Notification should be dispatched via ``karu.queue``."""

    queue: str | None = None
    connection: str | None = None
    tries: int = 3
    backoff: float | tuple[float, ...] = (1.0, 5.0, 30.0)
    timeout: float = 60.0
    after_commit: bool = True


@runtime_checkable
class NotificationChannel(Protocol):
    """Contract implemented by built-in and custom notification delivery channels."""

    async def send(self, notifiable: Any, notification: Notification) -> Any: ...


@dataclass(frozen=True, slots=True)
class SentNotification:
    """Recorded delivery entry used by NotificationFake and inspection helpers."""

    notifiable: Any
    notification: Notification
    channels: tuple[str, ...]
    queued: bool = False
