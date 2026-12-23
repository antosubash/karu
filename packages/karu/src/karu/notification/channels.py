"""Built-in notification channels (mail, database, broadcast, sms, slack) and DB migration."""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from karu import date as karu_date
from karu._internal.json import decode_json, encode_json_str
from karu.mail.message import Message
from karu.notification.types import Notification, NotificationError, resolve_route
from karu.slack.types import SlackMessage
from karu.sms.types import SmsMessage

_SQL_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

__all__ = [
    "BroadcastNotificationChannel",
    "DatabaseNotificationChannel",
    "MailNotificationChannel",
    "SlackNotificationChannel",
    "SmsNotificationChannel",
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
        route = resolve_route(notifiable, "mail")
        extra_to = self._coerce_mail_route(route)
        message = self._app.mail.resolve(mail_obj, to=extra_to)
        return message.to_json_dict()

    @staticmethod
    def _coerce_mail_route(route: Any) -> tuple[Any, ...]:
        if route is None:
            return ()
        if isinstance(route, str):
            return (route,)
        if isinstance(route, Sequence) and not isinstance(route, (bytes, bytearray)):
            return tuple(route)
        return (route,)

    async def send(self, notifiable: Any, notification: Notification) -> Any:
        mail_obj = notification.to_mail(notifiable)
        if isinstance(mail_obj, Message):
            return await self._app.mail.send_message(mail_obj)
        route = resolve_route(notifiable, "mail")
        extra_to = self._coerce_mail_route(route)
        return await self._app.mail.send(mail_obj, to=extra_to)

    async def send_queued(self, payload: Mapping[str, Any]) -> Any:
        message = Message.from_json_dict(payload)
        return await self._app.mail.send_message(message)


class DatabaseNotificationChannel:
    """Persist notifications to the SQL ``notifications`` table (lazy ``karu.db`` import)."""

    def __init__(self, app: Any, *, table: str = "notifications") -> None:
        # Validate without importing karu.db.dialect (keeps base install free of SQLAlchemy).
        if not _SQL_IDENT_RE.fullmatch(table):
            raise ValueError(f"Invalid notifications table identifier: {table!r}.")
        self._app = app
        self._table = table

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

    async def send(self, notifiable: Any, notification: Notification) -> str:
        row = self.prepare_queued(notifiable, notification)
        return await self.send_queued(row)

    async def send_queued(self, payload: Mapping[str, Any]) -> str:
        now = karu_date.now()
        notif_id = str(payload.get("id") or uuid.uuid4())
        await self._app.db.table(self._table).insert(
            {
                "id": notif_id,
                "type": str(payload["type"]),
                "notifiable_type": str(payload["notifiable_type"]),
                "notifiable_id": str(payload["notifiable_id"]),
                "data": str(payload["data"]),
                "read_at": None,
                "created_at": now,
                "updated_at": now,
            }
        )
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
        data = payload.get("data")
        return await self._app.broadcaster.publish(channels, event, data)


class SmsNotificationChannel:
    """Deliver notifications via ``app.sms``."""

    def __init__(self, app: Any) -> None:
        self._app = app

    def _build_sms(self, notifiable: Any, notification: Notification) -> SmsMessage:
        raw = notification.to_sms(notifiable)
        if isinstance(raw, SmsMessage):
            return raw
        if isinstance(raw, str):
            to = resolve_route(notifiable, "sms")
            if not to:
                raise NotificationError(
                    f"Cannot send SMS notification: {type(notifiable).__qualname__} "
                    "has no phone route."
                )
            return SmsMessage(to=str(to), body=raw)
        raise NotificationError("to_sms() must return an SmsMessage or str.")

    def prepare_queued(self, notifiable: Any, notification: Notification) -> dict[str, Any]:
        sms = self._build_sms(notifiable, notification)
        return {
            "to": sms.to,
            "body": sms.body,
            "from_": sms.from_,
            "metadata": dict(sms.metadata),
        }

    async def send(self, notifiable: Any, notification: Notification) -> Any:
        sms = self._build_sms(notifiable, notification)
        return await self._app.sms.send(sms)

    async def send_queued(self, payload: Mapping[str, Any]) -> Any:
        sms = SmsMessage(
            to=str(payload["to"]),
            body=str(payload["body"]),
            from_=payload.get("from_"),
            metadata=payload.get("metadata") or {},
        )
        return await self._app.sms.send(sms)


class SlackNotificationChannel:
    """Deliver notifications via ``app.slack``."""

    def __init__(self, app: Any) -> None:
        self._app = app

    def _build_slack(self, notifiable: Any, notification: Notification) -> SlackMessage:
        raw = notification.to_slack(notifiable)
        route = resolve_route(notifiable, "slack")
        route_channel = str(route) if route is not None else None
        if isinstance(raw, SlackMessage):
            if raw.channel is None and route_channel is not None:
                return replace(raw, channel=route_channel)
            return raw
        if isinstance(raw, str):
            return SlackMessage(text=raw, channel=route_channel)
        raise NotificationError("to_slack() must return a SlackMessage or str.")

    def prepare_queued(self, notifiable: Any, notification: Notification) -> dict[str, Any]:
        msg = self._build_slack(notifiable, notification)
        return {
            "text": msg.text,
            "channel": msg.channel,
            "blocks": [dict(b) for b in msg.blocks],
            "username": msg.username,
            "thread_ts": msg.thread_ts,
        }

    async def send(self, notifiable: Any, notification: Notification) -> Any:
        msg = self._build_slack(notifiable, notification)
        return await self._app.slack.send(msg)

    async def send_queued(self, payload: Mapping[str, Any]) -> Any:
        raw_blocks = payload.get("blocks") or ()
        msg = SlackMessage(
            text=str(payload.get("text", "")),
            channel=payload.get("channel"),
            blocks=tuple(dict(b) for b in raw_blocks),
            username=payload.get("username"),
            thread_ts=payload.get("thread_ts"),
        )
        return await self._app.slack.send(msg)
