"""Reusable backend-agnostic contract suite for ``karu.notification.NotificationChannel``."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from karu._internal.json import decode_json, encode_json_str
from karu.notification.types import Notification, NotificationChannel
from karu.testing.contracts._helpers import require_capability as check

__all__ = ["contract_notification_channel"]


async def contract_notification_channel(
    channel: NotificationChannel,
    *,
    notifiable: Any,
    notification: Notification,
    verify_delivered: Callable[[], Any] | None = None,
) -> None:
    """Verify a ``NotificationChannel`` satisfies the protocol and delivers cleanly."""
    check(
        isinstance(channel, NotificationChannel),
        "channel must satisfy karu.notification.NotificationChannel",
    )
    prepare: Any = getattr(channel, "prepare_queued", None)
    if prepare is not None:
        check(
            callable(getattr(channel, "send_queued", None)),
            "a channel with prepare_queued() must also have send_queued()",
        )
        payload = prepare(notifiable, notification)
        check(
            isinstance(payload, dict) and decode_json(encode_json_str(payload)) == payload,
            "prepare_queued() must return a dict that JSON keeps as it is",
        )
    await channel.send(notifiable, notification)
    if verify_delivered is not None:
        result = verify_delivered()
        if hasattr(result, "__await__"):
            result = await result
        check(bool(result), "verify_delivered() did not confirm delivery")
