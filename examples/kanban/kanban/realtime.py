"""Per-board real-time hub: presence, sender-excluding broadcasts and the WebSocket handler."""

from __future__ import annotations

import secrets
from typing import Any
from urllib.parse import urlsplit

from kanban.models import Board, User
from kanban.policies import membership_role
from kanban.sessions import session_user_id
from karu import model, services_of
from karu.reverb import ChannelHub, ChannelMember
from karu.web import WebSocket, WebSocketDisconnect

CLOSE_UNAUTHENTICATED = 4401
CLOSE_FORBIDDEN = 4403


def board_channel(board_id: int) -> str:
    return f"presence-board.{board_id}"


class BoardRealtime:
    """Service wrapping a per-App ``ChannelHub`` (single node; see FINDINGS for scale-out)."""

    def __init__(self) -> None:
        self.hub = ChannelHub()
        self.sockets: dict[str, Any] = {}
        self._socket_ids: dict[int, str] = {}
        self.hub.authorize("presence-board.{board_id}", self._authorize)

    async def _authorize(self, ws: Any, board_id: str) -> bool | dict[str, Any]:
        user: User | None = getattr(ws.state, "user", None)
        if user is None or user.id is None or not board_id.isdigit():
            return False
        if await membership_role(int(board_id), user.id) is None:
            return False
        return {"id": str(user.id), "info": {"name": user.name}}

    def register(self, ws: Any) -> str:
        socket_id = secrets.token_urlsafe(9)
        self.sockets[socket_id] = ws
        self._socket_ids[id(ws)] = socket_id
        return socket_id

    def forget(self, ws: Any) -> None:
        socket_id = self._socket_ids.pop(id(ws), None)
        if socket_id is not None:
            self.sockets.pop(socket_id, None)
        self.hub.disconnect(ws)

    def members(self, board_id: int) -> list[dict[str, Any]]:
        return [m.to_dict() for m in self.hub.members(board_channel(board_id))]

    async def publish(
        self,
        board_id: int,
        event: str,
        data: Any = None,
        *,
        sender_socket: str | None = None,
    ) -> int:
        """Broadcast to every viewer of the board except the sender's own socket."""
        exclude = self.sockets.get(sender_socket) if sender_socket else None
        return await self.hub.broadcast(board_channel(board_id), event, data, exclude=exclude)


def _origin_allowed(ws: WebSocket) -> bool:
    origin = ws.headers.get("origin")
    if not origin:
        return True  # non-browser client
    return urlsplit(origin).netloc == ws.headers.get("host", "")


async def board_socket(ws: WebSocket) -> None:
    """``/ws/boards/{board}``: authenticate via session cookie, join presence, relay events."""
    realtime = services_of(BoardRealtime)
    db = ws.app.db
    if not _origin_allowed(ws):
        await ws.close(code=CLOSE_FORBIDDEN)
        return
    uid = await session_user_id(ws)
    if uid is None:
        await ws.close(code=CLOSE_UNAUTHENTICATED)
        return
    user = await model.find(User, uid, db=db)
    board_raw = ws.path_value("board")
    board = await model.find(Board, int(board_raw), db=db) if board_raw.isdigit() else None
    if user is None or board is None or board.id is None:
        await ws.close(code=CLOSE_FORBIDDEN)
        return
    ws.state.user = user
    channel = board_channel(board.id)
    verdict = await realtime.hub.can_subscribe(channel, ws)
    if not isinstance(verdict, dict):
        await ws.close(code=CLOSE_FORBIDDEN)
        return

    await ws.accept()
    socket_id = realtime.register(ws)
    member = ChannelMember(id=verdict["id"], info=verdict["info"])
    realtime.hub.subscribe(channel, ws, member=member)
    await ws.send_json(
        {
            "channel": channel,
            "event": "hello",
            "data": {"socket_id": socket_id, "members": realtime.members(board.id)},
        }
    )
    await realtime.hub.broadcast(channel, "presence.joined", member.to_dict(), exclude=ws)
    try:
        while True:
            try:
                message = await ws.receive_json()
            except ValueError:
                await ws.send_json({"channel": channel, "event": "error", "data": "bad json"})
                continue
            kind = message.get("type") if isinstance(message, dict) else None
            if kind == "ping":
                await ws.send_json({"channel": channel, "event": "pong", "data": None})
            elif kind == "typing":
                payload = {"user": member.to_dict(), "card_id": message.get("card_id")}
                await realtime.hub.broadcast(channel, "card.typing", payload, exclude=ws)
    except WebSocketDisconnect:
        pass
    finally:
        realtime.forget(ws)
        still_here = any(m.id == member.id for m in realtime.hub.members(channel))
        if not still_here:
            await realtime.hub.broadcast(channel, "presence.left", member.to_dict())
