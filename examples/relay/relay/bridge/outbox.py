"""Per-socket bounded outbox: non-blocking fan-out, slow-consumer drop, and resume buffering.

``karu.reverb.ChannelHub.broadcast`` awaits ``ws.send_json`` for each subscriber in turn,
so one slow socket stalls every other subscriber of that channel (FINDINGS.md #3).
``Connection`` is what we subscribe into the hub instead of the raw WebSocket: its
``send_json`` only enqueues into a bounded ``asyncio.Queue`` and a dedicated writer task
drains it. When the queue is full the consumer is dropped (close code 4008) and the
hub prunes it because ``send_json`` raises.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from typing import Any

from relay.bridge.envelope import Envelope

__all__ = ["SLOW_CONSUMER_CLOSE", "Connection", "SlowConsumerError"]

SLOW_CONSUMER_CLOSE = 4008


class SlowConsumerError(RuntimeError):
    """Raised from ``send_json`` once the outbox overflowed; the hub then prunes the socket."""


class Connection:
    """Wraps a WebSocket with a bounded outbox; this object is what ChannelHub sees."""

    def __init__(
        self,
        ws: Any,
        *,
        conn_id: str,
        user: Any = None,
        outbox_size: int = 256,
        on_drop: Callable[[Connection], Any] | None = None,
    ) -> None:
        self.ws = ws
        self.id = conn_id
        self.user = user
        self.channels: set[str] = set()
        self.dropped = False
        self.sent = 0
        self.closed = asyncio.Event()
        self._queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=outbox_size)
        self._writer: asyncio.Task[None] | None = None
        self._on_drop = on_drop
        self._last_seq: dict[str, int] = {}
        self._resuming: dict[str, list[dict[str, Any]]] = {}

    # -- lifecycle -------------------------------------------------------------------------
    def start(self) -> None:
        if self._writer is None:
            self._writer = asyncio.create_task(self._drain(), name=f"relay-outbox:{self.id}")

    async def _drain(self) -> None:
        try:
            while True:
                frame = await self._queue.get()
                await self.ws.send_json(frame)
                self.sent += 1
        except asyncio.CancelledError:
            raise
        except Exception:
            self.closed.set()

    async def aclose(self) -> None:
        self.closed.set()
        if self._writer is not None:
            self._writer.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._writer
            self._writer = None

    @property
    def pending(self) -> int:
        return self._queue.qsize()

    def last_seq(self, channel: str) -> int:
        return self._last_seq.get(channel, 0)

    # -- ChannelHub-facing API -------------------------------------------------------------
    async def send_json(self, payload: dict[str, Any]) -> None:
        """Called by ``ChannelHub.broadcast``; never blocks on the network."""
        data = payload.get("data")
        frame = data.to_frame() if isinstance(data, Envelope) else payload
        self.offer(frame)

    def offer(self, frame: dict[str, Any]) -> None:
        if self.dropped or self.closed.is_set():
            raise SlowConsumerError(self.id)
        channel = frame.get("channel")
        seq = frame.get("seq")
        if isinstance(channel, str) and isinstance(seq, int) and seq > 0:
            if seq <= self._last_seq.get(channel, 0):
                return  # duplicate (resume overlap or gap repair) - drop silently
            if channel in self._resuming:
                self._resuming[channel].append(frame)
                return
            self._last_seq[channel] = seq
        try:
            self._queue.put_nowait(frame)
        except asyncio.QueueFull:
            self._drop()
            raise SlowConsumerError(self.id) from None

    def _drop(self) -> None:
        self.dropped = True
        if self._writer is not None:
            self._writer.cancel()
        self.closed.set()
        if self._on_drop is not None:
            self._on_drop(self)

    # -- resume ------------------------------------------------------------------------------
    def begin_resume(self, channel: str, last_seq: int) -> None:
        """Buffer live frames for ``channel`` while history after ``last_seq`` is replayed."""
        self._last_seq[channel] = last_seq
        self._resuming[channel] = []

    def finish_resume(self, channel: str, replay: list[dict[str, Any]]) -> int:
        """Send replayed history then the buffered live frames, deduplicated by seq."""
        buffered = self._resuming.pop(channel, [])
        count = 0
        for frame in sorted([*replay, *buffered], key=lambda f: int(f.get("seq", 0))):
            before = self._last_seq.get(channel, 0)
            self.offer(frame)
            count += int(self._last_seq.get(channel, 0) > before)
        return count
