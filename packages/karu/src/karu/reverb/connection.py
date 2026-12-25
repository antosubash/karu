"""Per-socket connection state: crypto-random socket id and a bounded outbox writer task."""

from __future__ import annotations

import asyncio
import contextlib
import re
import secrets
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "ACCESS_ENDED_CLOSE",
    "DEFAULT_OUTBOX_SIZE",
    "RECONNECT_CLOSE",
    "SLOW_CONSUMER_CLOSE",
    "SOCKET_ID_KEY",
    "ChannelMember",
    "Connection",
    "generate_socket_id",
    "is_valid_socket_id",
    "resolve_connections",
]

SLOW_CONSUMER_CLOSE = 4008
ACCESS_ENDED_CLOSE = 4001
RECONNECT_CLOSE = 4200
DEFAULT_OUTBOX_SIZE = 1024
SOCKET_ID_KEY = "karu.broadcast.socket_id"  # where the unit scope keeps the current socket id
_SOCKET_ID_RE = re.compile(r"[0-9]{1,20}\.[0-9]{1,20}")


@dataclass(frozen=True, slots=True)
class ChannelMember:
    """Presence roster record attached to a subscribed WebSocket connection."""

    id: str
    info: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "info": dict(self.info)}


def generate_socket_id() -> str:
    """Return a Pusher-compatible ``digits.digits`` socket id from the ``secrets`` CSPRNG."""
    return f"{secrets.randbelow(10**10)}.{secrets.randbelow(10**10)}"


def is_valid_socket_id(value: object) -> bool:
    """Return True when value is a well-formed ``digits.digits`` socket id."""
    return isinstance(value, str) and _SOCKET_ID_RE.fullmatch(value) is not None


def resolve_connections(
    lookup: Callable[[Any], Connection | None], exclude: Any
) -> list[Connection]:
    """Resolve a socket, Connection, socket id, or an iterable of them to live connections."""
    if exclude is None:
        return []
    if (
        isinstance(exclude, Iterable)
        and not isinstance(exclude, (str, bytes, bytearray, Mapping))
        and not hasattr(exclude, "send_json")
    ):
        items = list(exclude)
    else:
        items = [exclude]
    found = (lookup(item) for item in items)
    return [c for c in found if c is not None]


class Connection:
    """A hub-registered socket with a bounded outbox drained by one writer task.

    ``offer`` never awaits I/O: it ``put_nowait``s into the outbox. When the outbox is full the
    connection is marked slow and ``on_overflow`` runs (the hub closes it with code 4008).
    A send error marks the connection dead and ``on_dead`` runs (the hub prunes it).
    """

    __slots__ = (
        "_held",
        "_on_dead",
        "_on_overflow",
        "_outbox",
        "_progress",
        "_writer",
        "channels",
        "closed",
        "closing",
        "presence_events",
        "socket_id",
        "state",
        "user",
        "users",
        "ws",
    )

    def __init__(
        self,
        ws: Any,
        *,
        socket_id: str | None = None,
        user: str = "",
        outbox_size: int = DEFAULT_OUTBOX_SIZE,
        on_overflow: Callable[[Connection], None] | None = None,
        on_dead: Callable[[Connection], None] | None = None,
    ) -> None:
        self.ws = ws
        self.socket_id = socket_id or generate_socket_id()
        self.user = user  # key of the user of the handshake, "" for a guest
        # Everyone it was let in as: a page can log in, or change user, while its socket is open.
        self.users = {user} if user else set()
        self.channels: dict[str, ChannelMember | None] = {}
        self.closed = False
        self.presence_events = False
        self.state: dict[str, Any] = {}
        self._outbox: asyncio.Queue[tuple[str | None, Any]] = asyncio.Queue(
            maxsize=max(1, int(outbox_size))
        )
        self.closing: asyncio.Task[None] | None = None  # set when the hub closes the socket
        self._progress = asyncio.Event()
        self._writer: asyncio.Task[None] | None = None
        self._held: dict[str, list[Any]] = {}
        self._on_overflow = on_overflow
        self._on_dead = on_dead

    @property
    def pending(self) -> int:
        """Number of frames waiting in the outbox."""
        return self._outbox.qsize()

    def offer(self, payload: Any, *, channel: str | None = None, replay: bool = False) -> bool:
        """Queue payload for the writer; False when closed or the outbox overflowed.

        A ``replay`` frame doesn't wait for :meth:`release`.
        """
        if self.closed:
            return False
        held = self._held.get(channel) if channel is not None and not replay else None
        if held is not None:
            if len(held) >= self._outbox.maxsize:
                if self._on_overflow is not None:
                    self._on_overflow(self)
                return False
            held.append(payload)
            return True
        try:
            self._outbox.put_nowait((channel, payload))
        except asyncio.QueueFull:
            if self._on_overflow is not None:
                self._on_overflow(self)
            return False
        self._ensure_writer()
        return True

    def hold(self, channel: str) -> None:
        """Buffer ``channel`` frames (bounded by the outbox size) until :meth:`release`."""
        self._held.setdefault(channel, [])

    def release(self, channel: str, *, after_seq: int | None = None) -> None:
        """Queue held frames, dropping sequenced ones at or below ``after_seq`` (replayed)."""
        for payload in self._held.pop(channel, []):
            seq = payload.get("seq") if isinstance(payload, dict) else None
            if after_seq is not None and isinstance(seq, int) and seq <= after_seq:
                continue
            if not self.offer(payload, channel=channel):
                return

    def _ensure_writer(self) -> None:
        if self._writer is not None or self.closed:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._writer = loop.create_task(self._drain(), name=f"karu-reverb-writer:{self.socket_id}")

    async def _drain(self) -> None:
        while not self.closed:
            channel, payload = await self._outbox.get()
            try:
                if self.closed or (channel is not None and channel not in self.channels):
                    continue
                await self.ws.send_json(payload)
            except asyncio.CancelledError:
                raise
            except Exception:
                self.closed = True
                if self._on_dead is not None:
                    self._on_dead(self)
                return
            finally:
                self._outbox.task_done()
                self._progress.set()

    async def wait_for_room(self, *, stall: float) -> bool:
        """Wait until the outbox is less than half full.

        Returns False when the socket accepted no frame for ``stall`` seconds.
        """
        while not self.closed and self.pending * 2 >= self._outbox.maxsize:
            self._progress.clear()
            try:
                await asyncio.wait_for(self._progress.wait(), stall)
            except TimeoutError:
                return False
        return True

    async def flush(self) -> None:
        """Wait until every queued frame was written (or discarded on close)."""
        self._ensure_writer()
        if self._writer is None and not self._outbox.empty():
            return
        await self._outbox.join()

    def close(self) -> None:
        """Stop the writer and discard pending frames (idempotent)."""
        self.closed = True
        self._held.clear()
        self._progress.set()
        writer, self._writer = self._writer, None
        if writer is not None and writer is not _current_task():
            writer.cancel()
        while True:
            try:
                self._outbox.get_nowait()
            except asyncio.QueueEmpty:
                break
            self._outbox.task_done()

    async def close_socket(self, code: int) -> None:
        """Close the underlying WebSocket with code, ignoring transport errors."""
        close_fn = getattr(self.ws, "close", None)
        if callable(close_fn):
            with contextlib.suppress(Exception):
                await close_fn(code=code)


def _current_task() -> asyncio.Task[Any] | None:
    try:
        return asyncio.current_task()
    except RuntimeError:
        return None
