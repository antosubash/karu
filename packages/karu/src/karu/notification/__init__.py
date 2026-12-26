"""Karu multi-channel notifications: Notifiable, Notification, ShouldQueue, channels, manager."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from karu._internal.scope import require_app
from karu.notification.channels import (
    BroadcastNotificationChannel,
    DatabaseNotificationChannel,
    MailNotificationChannel,
    create_notifications_table,
    notifications_migration,
)
from karu.notification.inbox import NotificationInbox, StoredNotification
from karu.notification.manager import (
    NotificationInterceptorFn,
    NotificationManager,
    SendNotificationJob,
)
from karu.notification.push import (
    PushAction,
    PushMessage,
    PushNotificationChannel,
    PushSubscription,
    create_push_subscriptions_table,
    push_subscriptions_migration,
)
from karu.notification.types import (
    Notifiable,
    Notification,
    NotificationChannel,
    NotificationError,
    SentNotification,
    ShouldQueue,
    resolve_route,
)

__all__ = [
    "BroadcastNotificationChannel",
    "DatabaseNotificationChannel",
    "MailNotificationChannel",
    "Notifiable",
    "Notification",
    "NotificationChannel",
    "NotificationError",
    "NotificationInbox",
    "NotificationInterceptorFn",
    "NotificationManager",
    "PushAction",
    "PushMessage",
    "PushNotificationChannel",
    "PushSubscription",
    "SendNotificationJob",
    "SentNotification",
    "ShouldQueue",
    "StoredNotification",
    "create_notifications_table",
    "create_push_subscriptions_table",
    "notifications_migration",
    "push_subscriptions_migration",
    "resolve_route",
    "send",
    "send_now",
]


async def send(notifiables: Any, notification: Notification) -> None:
    """Send ``notification`` to ``notifiables`` via the active UnitScope's ``app.notifications``."""
    app = require_app("karu.notification.send")
    await app.notifications.send(notifiables, notification)


async def send_now(
    notifiables: Any,
    notification: Notification,
    *,
    channels: Sequence[str] | None = None,
) -> None:
    """Send ``notification`` immediately using the active UnitScope's ``app.notifications``."""
    app = require_app("karu.notification.send_now")
    await app.notifications.send_now(notifiables, notification, channels=channels)
