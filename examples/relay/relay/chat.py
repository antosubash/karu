"""Chat domain service shared by the HTTP API, WebSocket protocol, and inbound webhooks."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from karu import date, model, require_app, services_of
from karu.crypt import Encrypted
from karu.event import dispatch
from relay.bridge import Bridge, Connection
from relay.models import Integration, Message, Room, User, Webhook

__all__ = ["MessagePosted", "post_message", "queue_webhooks"]


@dataclass(frozen=True, slots=True)
class MessagePosted:
    message_id: int
    room_id: int
    room_slug: str
    seq: int
    body: str
    author: str


async def post_message(
    room: Room,
    body: str,
    *,
    user: User | None = None,
    integration: Integration | None = None,
    origin: Connection | None = None,
) -> Message:
    """Persist (encrypted) then fan out across all nodes; returns the stored message."""
    msg = await model.create(
        Message,
        {
            "room_id": room.id,
            "user_id": user.id if user else None,
            "integration_id": integration.id if integration else None,
            "body": Encrypted(body),
        },
    )
    author = user.name if user else (f"bot:{integration.name}" if integration else "system")
    payload: dict[str, Any] = {
        "id": msg.id,
        "body": body,
        "author": author,
        "user_id": msg.user_id,
        "sent_at": date.now().isoformat(),
    }
    seq = await services_of(Bridge).publish(room.channel, "message", payload, origin=origin)
    msg = await model.update(msg, {"seq": seq})
    await dispatch(
        MessagePosted(
            message_id=int(msg.id or 0),
            room_id=int(room.id or 0),
            room_slug=room.slug,
            seq=seq,
            body=body,
            author=author,
        )
    )
    return msg


async def queue_webhooks(event: MessagePosted) -> None:
    """Listener: enqueue one signed delivery job per active webhook of the room."""
    from relay.jobs import DeliverWebhook

    app = require_app("relay.queue_webhooks")
    hooks = await model.query(Webhook).where("room_id", event.room_id).where("active", True).get()
    for hook in hooks:
        await app.queue.dispatch(
            DeliverWebhook(
                webhook_id=int(hook.id or 0),
                event="message.posted",
                payload={
                    "room": event.room_slug,
                    "seq": event.seq,
                    "message_id": event.message_id,
                    "author": event.author,
                    "body": event.body,
                },
            ),
            after_commit=False,
        )
