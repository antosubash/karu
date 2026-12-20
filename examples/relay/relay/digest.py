"""Offline digest: e-mail users who are not present anywhere in the cluster about new messages.

Scheduled with ``on_one_server()`` + ``without_overlapping()`` so running ``schedule:work``
on every node still mails each user once. Presence is read from the *cluster-wide*
bridge store, not the local ChannelHub.
"""

from __future__ import annotations

from datetime import datetime

from karu import date, db, inspiring, model, require_app, services_of
from karu.mail import Email
from karu.schedule import Schedule
from relay.bridge import Bridge
from relay.models import Message, Room, User

__all__ = ["register_schedule", "send_offline_digests"]


def _since(user: User) -> datetime | None:
    stamps = [s for s in (user.last_seen_at, user.digest_sent_at, user.created_at) if s]
    return max(stamps) if stamps else None


async def send_offline_digests() -> int:
    app = require_app("relay.digest")
    bridge = services_of(Bridge)
    bridge.bind(app)  # works from `schedule:run` (no lifespan) as well as inside a node
    sender = bridge.settings.digest_from if bridge.settings else "relay@example.com"
    sent = 0
    for user in await model.query(User).order_by("id").get():
        room_ids = [
            int(x) for x in await db.table("room_user").where("user_id", user.id).pluck("room_id")
        ]
        if not room_ids:
            continue
        rooms = await model.query(Room).where_in("id", room_ids).get()
        if await _present_anywhere(bridge, user, rooms):
            continue
        query = model.query(Message).where_in("room_id", room_ids).order_by("id")
        if (since := _since(user)) is not None:
            query = query.where("created_at", ">", since)
        msgs = [m for m in await query.limit(200).get() if m.user_id != user.id]
        if not msgs:
            continue
        by_id = {r.id: r for r in rooms}
        lines = [{"room": by_id[m.room_id].slug, "seq": m.seq, "body": m.body.value} for m in msgs]
        await app.mail.send(
            Email()
            .from_(sender)
            .to(user.email)
            .subject(f"[Relay] {len(msgs)} new message(s) while you were away")
            .text_view(
                "digest.txt.jinja", {"user": user, "lines": lines, "quote": inspiring.quote()}
            )
        )
        await model.update(user, {"digest_sent_at": date.now()})
        sent += 1
    return sent


async def _present_anywhere(bridge: Bridge, user: User, rooms: list[Room]) -> bool:
    for room in rooms:
        if any(m["id"] == str(user.id) for m in await bridge.members(room.channel)):
            return True
    return False


def register_schedule(s: Schedule) -> None:
    s.call(send_offline_digests).every_fifteen_minutes().on_one_server().without_overlapping(
        expires_after=600.0
    ).name("relay:digest").description("E-mail offline users a digest of missed messages")
