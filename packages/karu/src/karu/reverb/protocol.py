"""Ready-made JSON WebSocket protocol: socket ids, channel subscribe/auth, presence, ping."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from karu._internal.json import decode_json
from karu._internal.scope import current_unit
from karu.reverb._authorize import RESTRICTED_PREFIXES, is_valid_channel_name
from karu.reverb._client_frames import (
    DEFAULT_FRAMES_PER_SECOND,
    FramePace,
    MessageHandler,
    run_message_handler,
)
from karu.reverb.access import ACCESS_LIFETIME, Access, AccessEndedError
from karu.reverb.connection import ACCESS_ENDED_CLOSE, SOCKET_ID_KEY, ChannelMember, Connection
from karu.reverb.handshake import current_user_id, run_websocket_handshake
from karu.reverb.hub import ChannelHub, MaxChannelsExceededError
from karu.reverb.resume import parse_since_seq, subscribe_and_reply
from karu.reverb.signing import ChannelAuthSigner, signer_for

__all__ = [
    "CONNECTION_ESTABLISHED",
    "DEFAULT_MAX_FRAME_BYTES",
    "MessageHandler",
    "member_from_auth",
    "serve",
]

CONNECTION_ESTABLISHED = "karu:connection_established"
DEFAULT_MAX_FRAME_BYTES = 65_536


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


async def _authorize(
    hub: ChannelHub, conn: Connection, channel: str, data: dict[str, Any], signer: Any
) -> tuple[Access | None, ChannelMember | None]:
    """Return the access that allows the subscription, or None, and the presence member.

    Signed ``auth`` token from POST /broadcasting/auth, else the hub's authorizers.
    """
    presence = channel.startswith("presence-")
    token = data.get("auth")
    if token is not None and channel.startswith(RESTRICTED_PREFIXES):
        raw_cd = data.get("channel_data") if presence else None
        channel_data = raw_cd if isinstance(raw_cd, str) else None
        access = (
            signer.verify(token, conn.socket_id, channel, channel_data)
            if isinstance(signer, ChannelAuthSigner)
            else None
        )
        if access is None or hub.ended.now() - access.checked_at > ACCESS_LIFETIME:
            return None, None
        if not presence:
            return access, None
        try:
            parsed = decode_json(channel_data or "")
        except ValueError:
            return None, None
        member = member_from_auth(parsed)
        return (access if member is not None else None), member
    access = Access(conn.user, hub.ended.now())
    outcome = await hub.can_subscribe(channel, conn.ws)
    if not outcome:
        return None, None
    if not presence:
        return access, None
    member = member_from_auth(outcome, current_user_id())
    return (access if member is not None else None), member


async def _subscribe(hub: ChannelHub, conn: Connection, data: dict[str, Any], signer: Any) -> None:
    channel = data.get("channel")
    if not isinstance(channel, str) or not is_valid_channel_name(channel):
        hub.send(conn, "karu:error", {"message": "Invalid channel name."})
        return
    valid_since, since_seq = parse_since_seq(data.get("since_seq"))
    if not valid_since:
        hub.send(conn, "karu:error", {"message": "Invalid since_seq."}, channel=channel)
        return
    access, member = await _authorize(hub, conn, channel, data, signer)
    if access is None:
        hub.send(conn, "karu:subscription_error", {"status": 403}, channel=channel)
        return
    try:
        await subscribe_and_reply(
            hub, conn, channel, member=member, since_seq=since_seq, access=access
        )
    except AccessEndedError:
        hub.drop(conn, ACCESS_ENDED_CLOSE)  # the client connects again and is checked again
    except MaxChannelsExceededError:
        hub.send(
            conn,
            "karu:error",
            {"code": 4009, "message": "Max channel subscriptions exceeded"},
            channel=channel,
        )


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
        reporter = getattr(getattr(conn.ws, "app", None), "error_reporter", None)
        error = await run_message_handler(on_message, conn, message, reporter)
        if error is not None:
            hub.send(conn, "karu:error", error)
    else:
        hub.send(conn, "karu:error", {"message": f"Unsupported event {str(event)[:64]!r}."})


async def serve(
    ws: Any,
    *,
    hub: ChannelHub | None = None,
    authenticate: bool = True,
    on_message: MessageHandler | None = None,
    max_frame_bytes: int = DEFAULT_MAX_FRAME_BYTES,
    max_frames_per_second: float = DEFAULT_FRAMES_PER_SECOND,
) -> None:
    """Serve the Karu channel protocol on ``ws`` until the client disconnects.

    1. With ``authenticate=True`` the route's HTTP middleware runs first so ``auth.user()``
       (and channel authorizers) see the session user. If middleware rejects or redirects,
       the socket is closed with code ``1008`` before ``accept()``.
    2. The socket is accepted and receives ``{"event": "karu:connection_established",
       "data": {"socket_id": "..."}}``; clients send that id back as ``X-Socket-ID``.
    3. Clients send ``karu:subscribe`` (``{"channel", "auth"?, "channel_data"?,
       "since_seq"?}``),
       ``karu:unsubscribe`` and ``karu:ping``; other events go to ``on_message``.

    ``on_message(conn, message)`` gets ``message["data"]`` as the client sent it, so validate it
    with ``karu.validation.validate``.
    An error in it is answered with ``karu:error``, and the socket stays open. A client that sends
    more than ``max_frames_per_second``, after a burst, is read more slowly.
    """
    from starlette.websockets import WebSocketDisconnect

    if int(max_frame_bytes) < 1:
        raise ValueError("max_frame_bytes must be >= 1.")
    frame_limit = int(max_frame_bytes)
    pace = FramePace(max_frames_per_second)

    app: Any = getattr(ws, "app", None)
    target = hub if hub is not None else app.reverb
    if authenticate:
        handshake = await run_websocket_handshake(ws)
        if not handshake.allowed:
            await ws.close(code=1008)
            return
    await ws.accept()
    conn = target.connect(ws)
    conn.presence_events = True
    if (unit := current_unit()) is not None:
        unit.set_extra(SOCKET_ID_KEY, conn.socket_id)
    signer = signer_for(app)
    target.send(conn, CONNECTION_ESTABLISHED, {"socket_id": conn.socket_id})
    try:
        while not conn.closed:
            await pace.wait(conn.socket_id)
            if conn.closed:
                break
            try:
                raw = await ws.receive_text()
            except KeyError:  # a binary frame has no "text"
                raw = None
            if conn.closed:  # its access ended while this frame was on its way
                break
            if not isinstance(raw, str):
                await ws.close(code=1003)  # unsupported data
                return
            if len(raw.encode("utf-8")) > frame_limit:
                await ws.close(code=1009)
                return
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
        if conn.closing is not None:
            await conn.closing  # so that the client sees its code, not the default one
