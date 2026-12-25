"""Zero-global-state in-process channel hub with per-socket bounded outboxes."""

from __future__ import annotations

import asyncio
import inspect
import math
import re
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime
from typing import Any

from karu.reverb._authorize import (
    RESTRICTED_PREFIXES,
    ChannelAuthFn,
    compile_channel_pattern,
    invoke_authorizer,
)
from karu.reverb.access import (
    ACCESS_LIFETIME,
    Access,
    AccessEndedError,
    EndedAccess,
    current_access,
)
from karu.reverb.backends import MEMBER_ADDED, MEMBER_REMOVED, HistoryBackend, PresenceBackend
from karu.reverb.connection import (
    ACCESS_ENDED_CLOSE,
    DEFAULT_OUTBOX_SIZE,
    RECONNECT_CLOSE,
    SLOW_CONSUMER_CLOSE,
    ChannelMember,
    Connection,
    resolve_connections,
)

__all__ = ["DEFAULT_MAX_CHANNELS_PER_CONNECTION", "ChannelHub", "MaxChannelsExceededError"]

DEFAULT_MAX_CHANNELS_PER_CONNECTION = 100
# Above this many subscribers on this node, frames carry ``spread``: the milliseconds over which
# clients should spread a request they make because of the frame. Whole seconds hide the exact
# number.
_CROWD = 20


class MaxChannelsExceededError(ValueError):
    """Raised when a connection attempts to exceed its channel subscription limit."""


class ChannelHub:
    """In-process pub/sub hub for WebSocket channels and presence.

    Every socket gets a :class:`Connection` with a string ``socket_id`` and a bounded outbox
    drained by its own writer task, so ``broadcast`` is O(subscribers) and never awaits socket
    I/O. A socket whose outbox overflows is dropped and closed with code 4008 (slow consumer).

    ``presence`` (a :class:`PresenceBackend`) makes rosters and member events cluster-wide;
    ``history`` (a :class:`HistoryBackend`) enables ``seq`` numbers and ``since_seq`` resume.
    Both are attached by the broadcast driver; ``None`` keeps everything in this process.
    """

    def __init__(
        self,
        *,
        outbox_size: int = DEFAULT_OUTBOX_SIZE,
        max_channels_per_connection: int = DEFAULT_MAX_CHANNELS_PER_CONNECTION,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if int(outbox_size) < 1:
            raise ValueError("ChannelHub outbox_size must be >= 1.")
        if int(max_channels_per_connection) < 1:
            raise ValueError("ChannelHub max_channels_per_connection must be >= 1.")
        self.outbox_size = int(outbox_size)
        self.max_channels_per_connection = int(max_channels_per_connection)
        self._authorizers: list[tuple[str, re.Pattern[str], ChannelAuthFn]] = []
        self._channels: dict[str, dict[str, Connection]] = {}
        self._by_ws: dict[int, Connection] = {}
        self._by_socket: dict[str, Connection] = {}
        self.ended = EndedAccess(clock)
        self._closing: set[asyncio.Task[Any]] = set()
        self.on_connect: Callable[[Connection], None] | None = None
        #: Why this hub takes no sockets, or "" when it does.
        self.refusal = ""
        self.presence: PresenceBackend | None = None
        self.history: HistoryBackend | None = None

    # -- authorization -------------------------------------------------------------------
    def authorize(self, channel_pattern: str, fn: ChannelAuthFn) -> None:
        """Register a sync or async authorization callback for channels matching pattern."""
        if not channel_pattern or not channel_pattern.strip():
            raise ValueError("Channel pattern must be a non-empty string.")
        cleaned = channel_pattern.strip()
        self._authorizers.append((cleaned, compile_channel_pattern(cleaned), fn))

    async def can_subscribe(self, channel: str, ws: Any) -> bool | dict[str, Any]:
        """Evaluate registered authorizers for ``channel``; private/presence fail closed.

        ``ws`` is whatever identifies the requester: the WebSocket on the socket path or the
        Request on ``POST /broadcasting/auth``. Use ``karu.auth.user()`` for the user.
        """
        for _raw, regex, fn in self._authorizers:
            match = regex.fullmatch(channel)
            if match is None:
                continue
            outcome = invoke_authorizer(fn, ws, match.groupdict())
            if inspect.isawaitable(outcome):
                outcome = await outcome
            if isinstance(outcome, Mapping):
                return dict(outcome)
            return bool(outcome)
        return not channel.startswith(RESTRICTED_PREFIXES)

    # -- connections -----------------------------------------------------------------------
    def connection(self, ws_or_socket_id: Any) -> Connection | None:
        """Return the Connection for a socket object, Connection, or socket id string."""
        if isinstance(ws_or_socket_id, Connection):
            return ws_or_socket_id if not ws_or_socket_id.closed else None
        if isinstance(ws_or_socket_id, str):
            return self._by_socket.get(ws_or_socket_id)
        conn = self._by_ws.get(id(ws_or_socket_id))
        return conn if conn is not None and conn.ws is ws_or_socket_id else None

    def connect(self, ws: Any) -> Connection:
        """Register ``ws`` (idempotent) and return its Connection with a fresh socket id.

        The connection belongs to ``auth.user()``. It is closed at once if that user's access
        ended while the socket was being opened, or if that was too long ago to tell.
        """
        existing = self.connection(ws)
        if existing is not None:
            return existing
        if self.refusal:
            raise RuntimeError(self.refusal)
        access = current_access()
        conn = Connection(
            ws,
            user=access.user if access is not None else "",
            outbox_size=self.outbox_size,
            on_overflow=self.drop_slow,
            on_dead=self._drop_dead,
        )
        self._by_ws[id(ws)] = conn
        self._by_socket[conn.socket_id] = conn
        if self.on_connect is not None:
            self.on_connect(conn)
        if (
            conn.user
            and access is not None
            and (
                self.ended.covers(access) or self.ended.now() - access.checked_at > ACCESS_LIFETIME
            )
        ):
            self.drop(conn, ACCESS_ENDED_CLOSE)
        return conn

    def socket_id(self, ws: Any) -> str | None:
        """Return the socket id assigned to ``ws``, or None if it is not connected."""
        conn = self.connection(ws)
        return conn.socket_id if conn is not None else None

    def subscribe(
        self,
        channel: str,
        ws: Any,
        *,
        member: ChannelMember | None = None,
        access: Access | None = None,
    ) -> None:
        """Subscribe ``ws`` to ``channel``, optionally recording presence ``member`` metadata.

        ``access`` is the check that allowed it. Raises ``AccessEndedError`` if it no longer holds.
        """
        conn = self.connect(ws) if not isinstance(ws, Connection) else ws
        if conn.closed:  # dropped while its authorizer ran: nothing would ever unsubscribe it
            return
        if access is not None:
            if self.ended.covers(access, channel):
                raise AccessEndedError(channel)
            if access.user:
                conn.users.add(access.user)
        if channel not in conn.channels and len(conn.channels) >= self.max_channels_per_connection:
            raise MaxChannelsExceededError(
                f"Max channel subscriptions ({self.max_channels_per_connection}) exceeded."
            )
        previous = conn.channels.get(channel)
        if previous is not None and member is not None and previous.id == member.id:
            conn.channels[channel] = member  # re-subscribe: refresh info, no new presence entry
            return
        if previous is not None:
            self._leave(conn, channel)
        announce = (
            member is not None
            and self.presence is None  # a backend announces joins itself
            and conn.presence_events
            and all(m.id != member.id for m in self.members(channel))
        )
        subs = self._channels.setdefault(channel, {})
        subs[conn.socket_id] = conn
        conn.channels[channel] = member
        if member is None:
            return
        if self.presence is not None:
            self.presence.enter(channel, conn.socket_id, member, announce=conn.presence_events)
        elif announce:
            self._fanout(channel, MEMBER_ADDED, member.to_dict(), except_socket=conn.socket_id)

    async def join(
        self, channel: str, ws: Any, member: ChannelMember, *, access: Access | None = None
    ) -> list[ChannelMember]:
        """Subscribe a presence ``member`` and return the (cluster-wide) roster after joining."""
        conn = self.connect(ws) if not isinstance(ws, Connection) else ws
        self.subscribe(channel, conn, member=member, access=access)
        if self.presence is None:
            return self.members(channel)
        await self.presence.settle((channel, conn.socket_id))
        return await self.presence.members(channel)

    async def roster(self, channel: str) -> list[ChannelMember]:
        """Presence members of ``channel`` across every node (this node without a backend)."""
        if self.presence is None:
            return self.members(channel)
        return await self.presence.members(channel)

    def unsubscribe(self, channel: str, ws: Any) -> None:
        """Remove ``ws`` from ``channel`` and prune empty channel registries."""
        conn = self.connection(ws)
        if conn is not None and channel in conn.channels:
            self._leave(conn, channel)

    def disconnect(self, ws: Any) -> None:
        """Remove ``ws`` from every channel, stop its writer, and forget its socket id."""
        conn = self.connection(ws)
        if conn is None:
            return
        for channel in list(conn.channels):
            self._leave(conn, channel)
        conn.close()
        if self._by_ws.get(id(conn.ws)) is conn:
            del self._by_ws[id(conn.ws)]
        if self._by_socket.get(conn.socket_id) is conn:
            del self._by_socket[conn.socket_id]

    def _leave(self, conn: Connection, channel: str) -> None:
        member = conn.channels.pop(channel, None)
        subs = self._channels.get(channel)
        if subs is not None and subs.get(conn.socket_id) is conn:
            del subs[conn.socket_id]
            if not subs:
                del self._channels[channel]
        if member is not None and self.presence is not None:
            self.presence.leave(channel, conn.socket_id, member, announce=conn.presence_events)
        elif (
            member is not None
            and conn.presence_events
            and all(m.id != member.id for m in self.members(channel))
        ):
            self._fanout(channel, MEMBER_REMOVED, member.to_dict())

    def end_access(self, user: str, channel: str | None = None) -> None:
        """End the access of the user with this ``user_key`` on this node.

        Closes their sockets, or with ``channel`` only unsubscribes them from it. Use
        ``karu.broadcast.disconnect_user()`` and ``remove_from_channel()`` to reach every node.
        """
        self.ended.add(user, channel)
        for conn in [c for c in self._by_socket.values() if user in c.users]:
            if channel is None:
                self.drop(conn, ACCESS_ENDED_CLOSE)
            elif channel in conn.channels:
                self._leave(conn, channel)
                self.send(conn, "karu:subscription_error", {"status": 403}, channel=channel)

    def missed_messages(self) -> None:
        """Make every client connect again, because this node was cut off from the others.

        It may have missed broadcasts and the end of someone's access.
        """
        self.ended.reset()
        for conn in list(self._by_socket.values()):
            self.drop(conn, RECONNECT_CLOSE)

    def drop_slow(self, conn: Connection) -> None:
        """Disconnect a socket that doesn't keep up and close it with code 4008."""
        self.drop(conn, SLOW_CONSUMER_CLOSE)

    def drop(self, conn: Connection, code: int) -> None:
        """Stop delivering to a socket now, and close it with ``code``."""
        self.disconnect(conn.ws)
        try:
            task = asyncio.get_running_loop().create_task(conn.close_socket(code))
        except RuntimeError:
            return
        conn.closing = task
        self._closing.add(task)
        task.add_done_callback(self._closing.discard)

    def _drop_dead(self, conn: Connection) -> None:
        self.disconnect(conn.ws)

    # -- fan-out ---------------------------------------------------------------------------
    def _fanout(
        self,
        channel: str,
        event: str,
        data: Any,
        *,
        exclude: Iterable[Connection] = (),
        except_socket: str | None = None,
        seq: int | None = None,
    ) -> int:
        subs = self._channels.get(channel)
        if not subs:
            return 0
        excluded = {c.socket_id for c in exclude}
        if except_socket:
            excluded.add(except_socket)
        payload: dict[str, Any] = {"channel": channel, "event": event, "data": data}
        if seq is not None:
            payload["seq"] = seq
        if len(subs) > _CROWD:
            payload["spread"] = 1000 * min(5, math.ceil(len(subs) / 100))
        queued = 0
        for socket_id, conn in list(subs.items()):
            if socket_id not in excluded and conn.offer(payload, channel=channel):
                queued += 1
        return queued

    async def broadcast(
        self,
        channel: str,
        event: str,
        data: Any = None,
        *,
        exclude: Any = None,
        except_socket: str | None = None,
        seq: int | None = None,
    ) -> int:
        """Queue a ``{channel, event, data}`` frame (plus ``seq`` when given) per subscriber.

        Returns how many sockets the frame was queued for. ``exclude`` takes socket objects
        (or an iterable of them); ``except_socket`` takes a socket id string (``to_others``).
        Never awaits socket I/O; use :meth:`flush` to wait for delivery in tests.
        """
        return self._fanout(
            channel,
            event,
            data,
            exclude=resolve_connections(self.connection, exclude),
            except_socket=except_socket,
            seq=seq,
        )

    def send(self, ws: Any, event: str, data: Any = None, *, channel: str | None = None) -> bool:
        """Queue a protocol frame for one socket through its outbox (keeps frame ordering)."""
        conn = self.connection(ws)
        if conn is None:
            return False
        frame: dict[str, Any] = {"event": event, "data": data}
        if channel is not None:
            frame = {"channel": channel, **frame}
        return conn.offer(frame)

    async def flush(self) -> None:
        """Wait until presence work settled and every outbox was written (tests, drain)."""
        if self.presence is not None:
            await self.presence.settle()
        for conn in list(self._by_socket.values()):
            await conn.flush()
        if self._closing:
            await asyncio.gather(*list(self._closing), return_exceptions=True)

    async def close(self) -> None:
        """Disconnect every socket (without closing transports) and wait for pending closes."""
        for conn in list(self._by_socket.values()):
            self.disconnect(conn.ws)
        if self.presence is not None:
            await self.presence.settle()
        if self._closing:
            await asyncio.gather(*list(self._closing), return_exceptions=True)

    # -- introspection ---------------------------------------------------------------------
    def members(self, channel: str) -> list[ChannelMember]:
        """Unique presence members subscribed to ``channel`` on *this node* (see ``roster``)."""
        seen: dict[str, ChannelMember] = {}
        for conn in self._channels.get(channel, {}).values():
            member = conn.channels.get(channel)
            if member is not None:
                seen.setdefault(member.id, member)
        return list(seen.values())

    def channels(self) -> list[str]:
        """Return sorted names of channels with at least one active subscriber."""
        return sorted(self._channels)

    @property
    def has_connections(self) -> bool:
        """Whether any socket is connected to this node."""
        return bool(self._by_socket)

    def connection_count(self, channel: str | None = None) -> int:
        """Return active socket count for ``channel``, or total subscribed sockets if omitted."""
        if channel is None:
            return sum(1 for conn in self._by_socket.values() if conn.channels)
        subs = self._channels.get(channel)
        return len(subs) if subs is not None else 0
