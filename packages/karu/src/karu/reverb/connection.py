"""Per-socket connection state: crypto-random socket id and a bounded outbox writer task."""

from __future__ import annotations

import asyncio
import contextlib
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "DEFAULT_OUTBOX_SIZE",
    "SLOW_CONSUMER_CLOSE",
    "ChannelMember",
    "Connection",
    "generate_socket_id",
    "is_valid_socket_id",
]

SLOW_CONSUMER_CLOSE = 4008
DEFAULT_OUTBOX_SIZE = 1024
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


class Connection:
    """A hub-registered socket with a bounded outbox drained by one writer task.

    ``offer`` never awaits I/O: it ``put_nowait``s into the outbox. When the outbox is full the
    connection is marked slow and ``on_overflow`` runs (the hub closes it with code 4008).
    A send error marks the connection dead and ``on_dead`` runs (the hub prunes it).
    """

    __slots__ = (
        "_on_dead",
        "_on_overflow",
        "_outbox",
        "_writer",
        "channels",
        "closed",
        "presence_events",
        "socket_id",
        "state",
        "ws",
    )

    def __init__(
        self,
        ws: Any,
        *,
        socket_id: str | None = None,
        outbox_size: int = DEFAULT_OUTBOX_SIZE,
        on_overflow: Callable[[Connection], None] | None = None,
        on_dead: Callable[[Connection], None] | None = None,
    ) -> None:
        self.ws = ws
        self.socket_id = socket_id or generate_socket_id()
        self.channels: dict[str, ChannelMember | None] = {}
        self.closed = False
        self.presence_events = False
        self.state: dict[str, Any] = {}
        self._outbox: asyncio.Queue[tuple[str | None, Any]] = asyncio.Queue(
            maxsize=max(1, int(outbox_size))
        )
        self._writer: asyncio.Task[None] | None = None
        self._on_overflow = on_overflow
        self._on_dead = on_dead

    @property
    def pending(self) -> int:
        """Number of frames waiting in the outbox."""
        return self._outbox.qsize()

    def offer(self, payload: Any, *, channel: str | None = None) -> bool:
        """Queue payload for the writer; False when closed or the outbox overflowed."""
        if self.closed:
            return False
        try:
            self._outbox.put_nowait((channel, payload))
        except asyncio.QueueFull:
            if self._on_overflow is not None:
                self._on_overflow(self)
            return False
        self._ensure_writer()
        return True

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

    async def flush(self) -> None:
        """Wait until every queued frame was written (or discarded on close)."""
        self._ensure_writer()
        if self._writer is None and not self._outbox.empty():
            return
        await self._outbox.join()

    def close(self) -> None:
        """Stop the writer and discard pending frames (idempotent)."""
        self.closed = True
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
