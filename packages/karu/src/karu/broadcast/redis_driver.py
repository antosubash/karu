"""Redis pub/sub broadcast driver: every node subscribes and delivers to its local hub.

It also attaches cluster-wide presence (:class:`RedisPresence`) and, with ``history`` > 0,
sequenced history (:class:`RedisHistory`) to the hub.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from typing import Any

from karu._internal.asyncfn import cancel_task
from karu._internal.clock import SystemClock
from karu._internal.json import decode_json, encode_json
from karu.broadcast._outage import OutageLog
from karu.broadcast.contracts import BroadcastMessage
from karu.broadcast.drivers import deliver_locally
from karu.broadcast.history import RedisHistory, split_sequenced
from karu.broadcast.presence import RedisPresence
from karu.reverb import ChannelHub, is_internal_event

__all__ = ["RedisDriver"]

_logger = logging.getLogger("karu.broadcast")
IDLE_SECONDS = 15.0
MAX_RECONNECT_DELAY = 8.0


class RedisDriver:
    """``PUBLISH`` each message on one pub/sub channel; a listener on every node re-delivers it.

    The publishing node receives its own message through the subscription too, so delivery
    follows a single path everywhere. Queue workers and CLI processes only publish; the
    listener starts on the first WebSocket connection (or ``await start()``) and reconnects
    with a delay when the subscription drops.

    Presence entries live under ``<channel>:presence:*`` with heartbeat scores
    (``presence_heartbeat`` seconds, expiring after ``presence_ttl``). With ``history`` > 0
    every non-protocol message is sequenced per channel and kept in a capped stream
    (``<channel>:hist:<name>``, ``history_ttl`` seconds after the last publish).
    """

    name = "redis"
    in_process = False

    def __init__(
        self,
        client: Callable[[], Any],
        hub: ChannelHub,
        *,
        channel: str = "karu_broadcast",
        reconnect_delay: float = 1.0,
        node_id: str | None = None,
        history: int = 0,
        history_ttl: float = 86400.0,
        presence: bool = True,
        presence_ttl: float = 30.0,
        presence_heartbeat: float = 10.0,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._client = client
        self.hub = hub
        self.channel = channel
        self.node_id = node_id or secrets.token_hex(8)
        self._reconnect_delay = reconnect_delay
        self._failures = 0
        self._outage = OutageLog(_logger, "The broadcast listener")
        self._task: asyncio.Task[None] | None = None
        self._ready = asyncio.Event()
        self._tried = asyncio.Event()  # the first attempt to subscribe worked, or failed
        self._missed_messages = False
        self.history: RedisHistory | None = None
        self.presence: RedisPresence | None = None
        if int(history) > 0:
            self.history = RedisHistory(client, prefix=channel, size=history, ttl=history_ttl)
            hub.history = self.history
        if presence:
            self.presence = RedisPresence(
                client,
                self.publish,
                prefix=channel,
                node_id=self.node_id,
                clock=clock or SystemClock().now,
                ttl=presence_ttl,
                heartbeat=presence_heartbeat,
            )
            hub.presence = self.presence

    @property
    def listening(self) -> bool:
        return self._task is not None and not self._task.done() and self._ready.is_set()

    async def publish(self, message: BroadcastMessage) -> None:
        payload = message.to_payload()
        if self.history is not None and not is_internal_event(message.event):
            await self.history.publish(
                self.channel, message.channels, encode_json(payload).decode()
            )
            return
        await self._client().publish(self.channel, encode_json(payload))

    async def end_access(self, user: str, channel: str | None) -> None:
        order = {"end_access": {"user": user, "channel": channel}, "node": self.node_id}
        await self._client().publish(self.channel, encode_json(order))

    def start_soon(self) -> None:
        """Start the listener from sync code (e.g. a hub connect hook) when a loop runs."""
        if self.presence is not None:
            self.presence.start_soon()
        if self._task is None or self._task.done():
            with contextlib.suppress(RuntimeError):
                self._task = asyncio.get_running_loop().create_task(
                    self._run(), name="karu-broadcast-redis-listener"
                )

    async def start(self, *, timeout: float = 5.0) -> None:
        """Start the listener (idempotent) and wait until the subscription is active.

        Doesn't wait while Redis is down: sockets opened meanwhile are closed once it is back.
        """
        self.start_soon()
        try:
            await asyncio.wait_for(self._tried.wait(), timeout)
        except TimeoutError:
            self._missed_messages = True

    async def stop(self) -> None:
        if self.presence is not None:
            await self.presence.stop()
        task, self._task = self._task, None
        self._ready.clear()
        self._tried.clear()
        self._missed_messages = False
        if task is not None:
            await cancel_task(task)

    async def _run(self) -> None:
        while True:
            try:
                await self._listen()
            except Exception as exc:
                self._missed_messages = True
                self._tried.set()
                self._outage.failed(exc)
            delay = self._reconnect_delay * 2 ** min(self._failures, 10)
            self._failures += 1
            await asyncio.sleep(min(delay, max(MAX_RECONNECT_DELAY, self._reconnect_delay)))

    async def _listen(self) -> None:
        pubsub = self._client().pubsub()
        try:
            await pubsub.subscribe(self.channel)
            pinged = False
            while True:
                # A timeout of its own, or a client set to a socket_timeout would take a quiet
                # channel for a lost connection. The ping tells them apart.
                item = await pubsub.get_message(timeout=IDLE_SECONDS)
                if item is None:
                    if pinged:
                        raise ConnectionError("Redis no longer answers on the pub/sub connection.")
                    await pubsub.ping()
                    pinged = True
                    continue
                pinged = False
                if item.get("type") == "subscribe":  # also after the client reconnected by itself
                    self._subscribed()
                elif item.get("type") == "message":
                    await self._deliver(item.get("data"))
        finally:
            self._ready.clear()
            with contextlib.suppress(Exception):  # must not replace a cancellation
                await pubsub.aclose()

    def _subscribed(self) -> None:
        self._failures = 0
        self._outage.worked()
        if self._missed_messages:
            self.hub.missed_messages()
        else:
            self.hub.ended.reset()
        self._missed_messages = True  # if it happens again
        self._ready.set()
        self._tried.set()

    async def _deliver(self, raw: Any) -> None:
        try:
            seqs, body = split_sequenced(raw)
            payload = decode_json(body)
            if "end_access" in payload:
                if payload["node"] != self.node_id:
                    ended = payload["end_access"]
                    self.hub.end_access(ended["user"], ended["channel"])
                return
            message = BroadcastMessage.from_payload(payload)
            if len(seqs) == len(message.channels):
                message = replace(message, seqs=tuple(seqs))
        except (ValueError, TypeError, KeyError, AttributeError, UnicodeDecodeError):
            _logger.warning("dropping malformed broadcast message from redis")
            return
        await deliver_locally(self.hub, message)
