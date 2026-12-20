"""WebSocket endpoint: JSON ``{"action": ...}`` frames over a ``ChannelHub``."""

from __future__ import annotations

import json
from typing import Any

from auction.realtime.hub import Realtime
from auction.tokens import user_from_token
from karu import services_of
from karu.reverb import ChannelMember
from karu.web import WebSocket, WebSocketDisconnect


async def _members(rt: Realtime, channel: str) -> list[dict[str, Any]]:
    return [m.to_dict() for m in rt.hub.members(channel)]


async def _subscribe(ws: WebSocket, rt: Realtime, channel: str) -> None:
    verdict = await rt.hub.can_subscribe(channel, ws)
    if verdict is False:
        await ws.send_json({"event": "subscription.denied", "channel": channel})
        return
    member = None
    if isinstance(verdict, dict):
        member = ChannelMember(id=str(verdict["id"]), info={"name": verdict.get("name", "")})
    rt.hub.subscribe(channel, ws, member=member)
    await ws.send_json({"event": "subscribed", "channel": channel})
    if member is not None:
        roster = await _members(rt, channel)
        await rt.hub.broadcast(
            channel, "presence.joined", {"member": member.to_dict(), "members": roster}
        )


async def _leave(ws: WebSocket, rt: Realtime, channel: str) -> None:
    rt.hub.unsubscribe(channel, ws)
    if channel.startswith("presence-"):
        await rt.hub.broadcast(
            channel, "presence.left", {"members": await _members(rt, channel)}, exclude=ws
        )


async def handle(ws: WebSocket) -> None:
    """``GET /ws?token=<bearer>`` — guests may only join public channels."""
    rt = services_of(Realtime)
    ws.state.user = await user_from_token(ws.query_params.get("token"))
    await ws.accept()
    user = ws.state.user
    await ws.send_json({"event": "welcome", "user_id": user.id if user else None})
    joined: set[str] = set()
    try:
        while True:
            try:
                frame = json.loads(await ws.receive_text())
            except json.JSONDecodeError:
                await ws.send_json({"event": "error", "message": "invalid JSON"})
                continue
            action = frame.get("action") if isinstance(frame, dict) else None
            channel = str(frame.get("channel", "")) if isinstance(frame, dict) else ""
            if action == "subscribe" and channel:
                await _subscribe(ws, rt, channel)
                if channel in rt.hub.channels() and rt.hub.connection_count(channel):
                    joined.add(channel)
            elif action == "unsubscribe" and channel:
                await _leave(ws, rt, channel)
                joined.discard(channel)
            elif action == "members":
                await ws.send_json(
                    {"event": "members", "channel": channel, "members": await _members(rt, channel)}
                )
            elif action == "ping":
                await ws.send_json({"event": "pong"})
            else:
                await ws.send_json({"event": "error", "message": "unknown action"})
    except WebSocketDisconnect:
        pass
    finally:
        for channel in tuple(joined):
            await _leave(ws, rt, channel)
        rt.hub.disconnect(ws)
