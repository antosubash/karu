"""WebSocket protocol handler (``/ws?token=...``).

Client -> server frames (JSON):
  {"action": "subscribe", "channel": "presence-room.lobby", "last_seq": 41?}
  {"action": "unsubscribe", "channel": "..."}
  {"action": "send", "channel": "presence-room.lobby", "body": "hi", "echo": true}
  {"action": "whisper", "channel": "presence-room.lobby", "event": "typing", "data": {...}}
  {"action": "ping", "t": 123.4}
Server -> client frames always carry ``event``; fan-out frames also carry ``channel``,
``seq`` (per-channel, gap-free, cluster-wide) and ``node`` (publishing node).
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

from karu import date, inspiring, log, model, services_of
from karu import str as karu_str
from karu._internal.json import decode_json
from karu.auth import allows, set_current_user
from karu.web import WebSocket, WebSocketDisconnect
from relay.auth import can_post_to_room, user_from_token
from relay.bridge import SLOW_CONSUMER_CLOSE, Bridge, Connection
from relay.chat import post_message
from relay.models import Room, User

__all__ = ["websocket_handler"]

_ROOM_PREFIX = "presence-room."


async def websocket_handler(ws: WebSocket) -> None:
    bridge = services_of(Bridge)
    user = await user_from_token(ws.query_params.get("token"))
    if user is None:
        await ws.close(code=4401)
        return
    await ws.accept()
    set_current_user(user)
    log.with_(user_id=user.id, node=bridge.node_id)
    await bridge.ensure_started()
    settings = bridge.settings
    conn = Connection(
        ws,
        conn_id=karu_str.uuid7(),
        user=user,
        outbox_size=settings.outbox_size if settings else 256,
        on_drop=lambda c: _on_drop(bridge, c),
    )
    bridge.attach(conn)
    conn.start()
    conn.offer(
        {
            "event": "welcome",
            "data": {"node": bridge.node_id, "conn": conn.id, "quote": inspiring.quote()},
        }
    )
    await _touch(user)
    reader = asyncio.create_task(_read_loop(bridge, conn, ws))
    closed = asyncio.create_task(conn.closed.wait())
    try:
        await asyncio.wait({reader, closed}, return_when=asyncio.FIRST_COMPLETED)
        if conn.dropped:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(ws.close(code=SLOW_CONSUMER_CLOSE), 1.0)
    finally:
        for task in (reader, closed):
            task.cancel()
        await asyncio.gather(reader, closed, return_exceptions=True)
        await conn.aclose()
        await bridge.disconnect(conn)
        await _touch(user)


def _on_drop(bridge: Bridge, conn: Connection) -> None:
    bridge.stats["dropped_consumers"] += 1
    log.warning("relay.ws.slow_consumer_dropped", conn=conn.id, pending=conn.pending)


async def _touch(user: User) -> None:
    await model.update(user, {"last_seen_at": date.now()})


async def _read_loop(bridge: Bridge, conn: Connection, ws: WebSocket) -> None:
    while True:
        try:
            raw = await ws.receive_text()
        except WebSocketDisconnect:
            return
        try:
            msg = decode_json(raw)
        except ValueError:
            conn.offer({"event": "error", "data": {"error": "invalid json"}})
            continue
        if not isinstance(msg, dict):
            conn.offer({"event": "error", "data": {"error": "frame must be an object"}})
            continue
        reply = await _dispatch(bridge, conn, msg)
        if reply is not None:
            conn.offer(reply)


async def _dispatch(bridge: Bridge, conn: Connection, msg: dict[str, Any]) -> dict[str, Any] | None:
    action = msg.get("action")
    channel = str(msg.get("channel") or "")
    ref = msg.get("ref")
    if action == "ping":
        data = {"t": msg.get("t"), "server": date.now().timestamp()}
        return {"event": "pong", "ref": ref, "data": data}
    if not channel:
        return {"event": "error", "ref": ref, "data": {"error": "channel required"}}
    if action == "subscribe":
        last = msg.get("last_seq")
        result = await bridge.subscribe(
            conn, channel, last_seq=int(last) if isinstance(last, int) else None
        )
        event = "subscribed" if result.pop("ok") else "subscription_error"
        return {"event": event, "ref": ref, "channel": channel, "data": result}
    if action == "unsubscribe":
        await bridge.unsubscribe(conn, channel)
        return {"event": "unsubscribed", "ref": ref, "channel": channel, "data": {}}
    if channel not in conn.channels:
        return {"event": "error", "ref": ref, "data": {"error": "not subscribed"}}
    if action == "whisper":
        name = str(msg.get("event") or "whisper")[:64]
        await bridge.publish(channel, f"client-{name}", msg.get("data"), origin=conn)
        return None
    if action == "send":
        return await _send(conn, channel, msg, ref)
    return {"event": "error", "ref": ref, "data": {"error": f"unknown action {action!r}"}}


async def _send(conn: Connection, channel: str, msg: dict[str, Any], ref: Any) -> dict[str, Any]:
    body = msg.get("body")
    if not channel.startswith(_ROOM_PREFIX) or not isinstance(body, str) or not body.strip():
        return {"event": "error", "ref": ref, "data": {"error": "body required for rooms"}}
    room = await model.query(Room).where("slug", channel.removeprefix(_ROOM_PREFIX)).first()
    if room is None or not await allows(can_post_to_room, room, user=conn.user):
        return {"event": "error", "ref": ref, "data": {"error": "forbidden"}}
    origin = None if msg.get("echo", True) else conn
    stored = await post_message(room, body.strip()[:4000], user=conn.user, origin=origin)
    return {"event": "sent", "ref": ref, "data": {"id": stored.id, "seq": stored.seq}}
