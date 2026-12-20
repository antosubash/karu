"""Ready-made JSON WebSocket protocol: socket ids, channel subscribe/auth, presence, ping."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from karu._internal.json import decode_json
from karu.reverb._authorize import RESTRICTED_PREFIXES, is_valid_channel_name
from karu.reverb.connection import ChannelMember, Connection
from karu.reverb.handshake import authenticate_websocket
from karu.reverb.hub import ChannelHub
from karu.reverb.signing import ChannelAuthSigner, signer_for

__all__ = [
    "CONNECTION_ESTABLISHED",
    "MessageHandler",
    "member_from_auth",
    "serve",
]

CONNECTION_ESTABLISHED = "karu:connection_established"
type MessageHandler = Callable[[Connection, dict[str, Any]], Awaitable[None] | None]


def member_from_auth(outcome: object, fallback_id: object = None) -> ChannelMember | None:
    """Build a presence member from an authorizer result (``id``/``user_id`` + ``info``)."""
    if isinstance(outcome, Mapping):
        data = dict(outcome)
        raw_id = data.pop("id", data.pop("user_id", None))
        info = data.pop("info", data.pop("user_info", None))
        if raw_id is None:
            raw_id = fallback_id
        if raw_id is None:
            return None
        return ChannelMember(id=str(raw_id), info=dict(info) if isinstance(info, Mapping) else data)
    if outcome and fallback_id is not None:
        return ChannelMember(id=str(fallback_id))
    return None


def _auth_id() -> object:
    from karu.auth.via import id as auth_id

    return auth_id()


async def _authorize(
    hub: ChannelHub, conn: Connection, channel: str, data: dict[str, Any], signer: Any
) -> tuple[bool, ChannelMember | None]:
    """Signed ``auth`` token from POST /broadcasting/auth, else the hub's authorizers."""
    presence = channel.startswith("presence-")
    token = data.get("auth")
    if token is not None and channel.startswith(RESTRICTED_PREFIXES):
        raw_cd = data.get("channel_data") if presence else None
        channel_data = raw_cd if isinstance(raw_cd, str) else None
        if not isinstance(signer, ChannelAuthSigner) or not signer.verify(
            token, conn.socket_id, channel, channel_data
        ):
            return False, None
        if not presence:
            return True, None
        try:
            parsed = decode_json(channel_data or "")
        except ValueError:
            return False, None
        member = member_from_auth(parsed)
        return member is not None, member
    outcome = await hub.can_subscribe(channel, conn.ws)
    if not outcome:
        return False, None
    if not presence:
        return True, None
    member = member_from_auth(outcome, _auth_id())
    return member is not None, member


def _presence_payload(hub: ChannelHub, channel: str) -> dict[str, Any]:
    members = hub.members(channel)
    return {
        "presence": {
            "ids": [m.id for m in members],
            "hash": {m.id: dict(m.info) for m in members},
            "count": len(members),
        }
    }


async def _subscribe(hub: ChannelHub, conn: Connection, data: dict[str, Any], signer: Any) -> None:
    channel = data.get("channel")
    if not isinstance(channel, str) or not is_valid_channel_name(channel):
        hub.send(conn, "karu:error", {"message": "Invalid channel name."})
        return
    allowed, member = await _authorize(hub, conn, channel, data, signer)
    if not allowed:
        hub.send(conn, "karu:subscription_error", {"status": 403}, channel=channel)
        return
    hub.subscribe(channel, conn, member=member)
    payload = _presence_payload(hub, channel) if channel.startswith("presence-") else {}
    hub.send(conn, "karu_internal:subscription_succeeded", payload, channel=channel)


async def _dispatch(
    hub: ChannelHub,
    conn: Connection,
    message: dict[str, Any],
    signer: Any,
    on_message: MessageHandler | None,
) -> None:
    event = message.get("event")
    raw_data = message.get("data")
    data = raw_data if isinstance(raw_data, dict) else {}
    if event == "karu:subscribe":
        await _subscribe(hub, conn, data, signer)
    elif event == "karu:unsubscribe":
        channel = data.get("channel")
        if isinstance(channel, str):
            hub.unsubscribe(channel, conn)
    elif event == "karu:ping":
        hub.send(conn, "karu:pong", {})
    elif on_message is not None:
        outcome = on_message(conn, message)
        if inspect.isawaitable(outcome):
            await outcome
    else:
        hub.send(conn, "karu:error", {"message": f"Unsupported event {str(event)[:64]!r}."})


async def serve(
    ws: Any,
    *,
    hub: ChannelHub | None = None,
    authenticate: bool = True,
    on_message: MessageHandler | None = None,
) -> None:
    """Serve the Karu channel protocol on ``ws`` until the client disconnects.

    1. With ``authenticate=True`` the route's HTTP middleware runs first so ``auth.user()``
       (and channel authorizers) see the session user.
    2. The socket is accepted and receives ``{"event": "karu:connection_established",
       "data": {"socket_id": "..."}}``; clients send that id back as ``X-Socket-ID``.
    3. Clients send ``karu:subscribe`` (``{"channel", "auth"?, "channel_data"?}``),
       ``karu:unsubscribe`` and ``karu:ping``; other events go to ``on_message``.
    """
    from starlette.websockets import WebSocketDisconnect

    from karu._internal.scope import current_unit

    app: Any = getattr(ws, "app", None)
    target = hub if hub is not None else app.reverb
    if authenticate:
        await authenticate_websocket(ws)
    await ws.accept()
    broadcaster = getattr(app, "_broadcaster", None)
    if broadcaster is not None:
        await broadcaster.start()
    conn = target.connect(ws)
    conn.presence_events = True
    if (unit := current_unit()) is not None:
        unit.set_extra("karu.broadcast.socket_id", conn.socket_id)
    signer = signer_for(app)
    target.send(conn, CONNECTION_ESTABLISHED, {"socket_id": conn.socket_id})
    try:
        while not conn.closed:
            raw = await ws.receive_text()
            try:
                message = decode_json(raw)
            except ValueError:
                message = None
            if not isinstance(message, dict):
                target.send(conn, "karu:error", {"message": "Frames must be JSON objects."})
                continue
            await _dispatch(target, conn, message, signer, on_message)
    except WebSocketDisconnect:
        pass
    finally:
        target.disconnect(ws)
