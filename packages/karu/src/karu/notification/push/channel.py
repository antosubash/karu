"""The ``push`` channel: notifications on the devices of a user, also when the app is closed."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from karu.notification.push.message import PushMessage
from karu.notification.types import Notification, NotificationError, resolve_route
from karu.reverb.access import user_key

__all__ = ["PushNotificationChannel"]

_JOB_OPTIONS = ("queue", "connection", "tries", "backoff", "timeout")


class PushNotificationChannel:
    """Deliver notifications via ``app.push``."""

    def __init__(self, app: Any) -> None:
        self._app = app

    def _resolve(self, notifiable: Any, notification: Notification) -> tuple[str, PushMessage]:
        message = notification.to_push(notifiable)
        if not isinstance(message, PushMessage):
            raise NotificationError("to_push() must return a PushMessage.")
        message = message.tagged()
        message.encode(self._app.urls)  # one that can't be sent fails here, not in a worker
        # Devices belong to a user, so that is what another kind of notifiable routes to.
        route = resolve_route(notifiable, "push")
        return user_key(notifiable if route is None else route), message

    def prepare_queued(self, notifiable: Any, notification: Notification) -> dict[str, Any]:
        key, message = self._resolve(notifiable, notification)
        options = {name: getattr(notification, name, None) for name in _JOB_OPTIONS}
        if isinstance(options["backoff"], tuple):
            options["backoff"] = list(options["backoff"])
        return {
            "user_key": key,
            "message": message.to_json_dict(),
            "notification_type": notification.database_type(),
            "job": options,
        }

    async def send(self, notifiable: Any, notification: Notification) -> int:
        """Send at once, and return how many devices got it. Only a queued one is tried again."""
        key, message = self._resolve(notifiable, notification)
        delivered, _ = await self._app.push.deliver(key, message)
        return delivered

    async def send_queued(self, payload: Mapping[str, Any]) -> int:
        """Send, and have the queue try the devices again whose push service had a problem."""
        message = PushMessage.from_json_dict(payload["message"])
        delivered, later = await self._app.push.deliver(
            payload["user_key"], message, only=payload.get("only")
        )
        if later and not delivered:
            raise NotificationError(f"Push failed for {len(later)} device(s), try again later.")
        if later:
            # This job is done for the others, which must not get the message twice.
            await self._queue_rest({**payload, "only": later})
        return delivered

    async def _queue_rest(self, payload: dict[str, Any]) -> None:
        from karu.notification.manager import SendNotificationJob

        options = {name: value for name, value in payload["job"].items() if value is not None}
        queue, connection = options.pop("queue", None), options.pop("connection", None)
        backoff = options.get("backoff", 1.0)
        if isinstance(backoff, list):
            options["backoff"] = tuple(backoff)
            backoff = backoff[0] if backoff else 0.0
        job = SendNotificationJob("push", payload["notification_type"], payload, **options)
        await self._app.queue.dispatch(job, queue=queue, connection=connection, delay=backoff)
