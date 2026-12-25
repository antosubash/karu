"""Built-in notification channels (mail, database, broadcast) and DB migration."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from typing import Any

from karu import dates as karu_date
from karu._internal.json import decode_json, encode_client_json, encode_json_str
from karu._internal.strings import validate_sql_identifier
from karu.broadcast.channels import channel_name
from karu.broadcast.contracts import BroadcastMessage
from karu.mail.message import Message
from karu.notification.inbox import NotificationInbox
from karu.notification.types import Notification, NotificationError, resolve_route

__all__ = [
    "BroadcastNotificationChannel",
    "DatabaseNotificationChannel",
    "MailNotificationChannel",
    "create_notifications_table",
    "notifications_migration",
]


async def create_notifications_table(schema: Any, *, table: str = "notifications") -> None:
    """Create the ``notifications`` table for ``DatabaseNotificationChannel``."""
    from karu.db.dialect import validate_identifier

    tbl = validate_identifier(table)
    if await schema.has_table(tbl):
        return

    def _notifications_bp(bp: Any) -> None:
        bp.string("id", 36).primary()
        bp.string("type", 255)
        bp.string("notifiable_type", 255)
        bp.string("notifiable_id", 255)
        bp.text("data")
        bp.timestamp_tz("read_at").nullable()
        bp.timestamps_tz()
        bp.index(("notifiable_type", "notifiable_id"))

    await schema.create(tbl, _notifications_bp)


def notifications_migration(
    *,
    name: str = "0000_create_notifications_table",
    table: str = "notifications",
) -> Any:
    """Return a forward-only ``Migration`` that creates the ``notifications`` table."""
    from karu.db.dialect import validate_identifier
    from karu.migrate import Migration

    tbl = validate_identifier(table)

    async def _up(schema: Any) -> None:
        await create_notifications_table(schema, table=tbl)

    return Migration(name=name, up=_up)


class MailNotificationChannel:
    """Deliver notifications via ``app.mail``."""

    def __init__(self, app: Any) -> None:
        self._app = app

    def prepare_queued(self, notifiable: Any, notification: Notification) -> dict[str, Any]:
        mail_obj = notification.to_mail(notifiable)
        if isinstance(mail_obj, Message):
            return mail_obj.to_json_dict()
        return self._app.mail.resolve(mail_obj, to=self._mail_route(notifiable)).to_json_dict()

    @staticmethod
    def _mail_route(notifiable: Any) -> tuple[Any, ...]:
        route = resolve_route(notifiable, "mail")
        if route is None:
            return ()
        if isinstance(route, Sequence) and not isinstance(route, str):
            return tuple(route)
        return (route,)

    async def send(self, notifiable: Any, notification: Notification) -> Any:
        mail_obj = notification.to_mail(notifiable)
        if isinstance(mail_obj, Message):
            return await self._app.mail.send_message(mail_obj)
        return await self._app.mail.send(mail_obj, to=self._mail_route(notifiable))

    async def send_queued(self, payload: Mapping[str, Any]) -> Any:
        message = Message.from_json_dict(payload)
        return await self._app.mail.send_message(message)


class DatabaseNotificationChannel:
    """Persist notifications to the SQL ``notifications`` table (lazy ``karu.db`` import)."""

    def __init__(self, app: Any, *, table: str = "notifications") -> None:
        self._app = app
        self._table = validate_sql_identifier(table, label="notifications table identifier")

    def prepare_queued(self, notifiable: Any, notification: Notification) -> dict[str, Any]:
        data = notification.to_database(notifiable)
        if not isinstance(data, Mapping):
            raise NotificationError("to_database() must return a mapping.")
        notifiable_id = resolve_route(notifiable, "database")
        if notifiable_id is None:
            raise NotificationError(
                f"Cannot persist database notification: {type(notifiable).__qualname__} has no id."
            )
        encoded = encode_json_str(dict(data))
        return {
            "id": str(uuid.uuid4()),
            "type": notification.database_type(),
            "notifiable_type": type(notifiable).__qualname__,
            "notifiable_id": str(notifiable_id),
            "data": encoded,
        }

    def inbox(self, notifiable: Any) -> NotificationInbox:
        return NotificationInbox(self._app.db, self._table, notifiable)

    async def send(self, notifiable: Any, notification: Notification) -> str:
        row = self.prepare_queued(notifiable, notification)
        return await self.send_queued(row)

    async def send_queued(self, payload: Mapping[str, Any]) -> str:
        now = karu_date.now()
        notif_id = str(payload.get("id") or uuid.uuid4())
        row = {
            "id": notif_id,
            "type": str(payload["type"]),
            "notifiable_type": str(payload["notifiable_type"]),
            "notifiable_id": str(payload["notifiable_id"]),
            "data": str(payload["data"]),
            "read_at": None,
            "created_at": now,
            "updated_at": now,
        }
        # A retried job carries the same id: keep the row an earlier attempt already stored.
        await self._app.db.table(self._table).upsert([row], ("id",), idempotent=True)
        return notif_id


class BroadcastNotificationChannel:
    """Publish notifications to ``app.broadcaster``."""

    def __init__(self, app: Any) -> None:
        self._app = app

    def _resolve_broadcast(
        self, notifiable: Any, notification: Notification
    ) -> tuple[list[str], str, dict[str, Any]]:
        raw = notification.to_broadcast(notifiable)
        if not isinstance(raw, Mapping):
            raise NotificationError("to_broadcast() must return a mapping.")
        route = resolve_route(notifiable, "broadcast")
        if route is None:
            raise NotificationError(
                f"Cannot broadcast notification: {type(notifiable).__qualname__} "
                "has no broadcast route."
            )
        channels = (
            [str(c) for c in route]
            if isinstance(route, Sequence) and not isinstance(route, (str, bytes, bytearray))
            else [str(route)]
        )
        return channels, notification.broadcast_as(), dict(raw)

    def prepare_queued(self, notifiable: Any, notification: Notification) -> dict[str, Any]:
        channels, event, raw_data = self._resolve_broadcast(notifiable, notification)
        return {
            "channels": channels,
            "event": event,
            "data": decode_json(encode_json_str(raw_data)),
        }

    async def send(self, notifiable: Any, notification: Notification) -> Any:
        channels, event, raw_data = self._resolve_broadcast(notifiable, notification)
        return await self._app.broadcaster.publish(channels, event, raw_data)

    async def send_queued(self, payload: Mapping[str, Any]) -> Any:
        channels = list(payload.get("channels", ()))
        event = str(payload["event"])
        data = decode_json(encode_client_json(payload.get("data")))
        # Unlike publish(), this raises if it can't be sent, so that the job is tried again.
        await self._app.broadcaster.publish_message(
            BroadcastMessage(tuple(dict.fromkeys(channel_name(c) for c in channels)), event, data)
        )
