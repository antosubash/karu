"""Redis pub/sub broadcast driver: every node subscribes and delivers to its local hub."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
from collections.abc import Callable
from typing import Any

from karu._internal.json import decode_json, encode_json
from karu.broadcast.contracts import BroadcastMessage
from karu.broadcast.drivers import deliver_locally
from karu.reverb import ChannelHub

__all__ = ["RedisDriver"]

_logger = logging.getLogger("karu.broadcast")


class RedisDriver:
    """``PUBLISH`` each message on one pub/sub channel; a listener on every node re-delivers it.

    The publishing node receives its own message through the subscription too, so delivery
    follows a single path everywhere. Queue workers and CLI processes only publish; the
    listener starts on the first WebSocket connection (or ``await start()``) and reconnects
    with a delay when the subscription drops.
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
    ) -> None:
        self._client = client
        self.hub = hub
        self.channel = channel
        self.node_id = node_id or secrets.token_hex(8)
        self._reconnect_delay = reconnect_delay
        self._task: asyncio.Task[None] | None = None
        self._ready = asyncio.Event()

    @property
    def listening(self) -> bool:
        return self._task is not None and not self._task.done() and self._ready.is_set()

    async def publish(self, message: BroadcastMessage) -> None:
        payload = {**message.to_payload(), "node": self.node_id}
        await self._client().publish(self.channel, encode_json(payload))

    def start_soon(self) -> None:
        """Start the listener from sync code (e.g. a hub connect hook) when a loop runs."""
        if self._task is None or self._task.done():
            with contextlib.suppress(RuntimeError):
                self._task = asyncio.get_running_loop().create_task(
                    self._run(), name="karu-broadcast-redis-listener"
                )

    async def start(self, *, timeout: float = 5.0) -> None:
        """Start the listener (idempotent) and wait until the subscription is active."""
        self.start_soon()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._ready.wait(), timeout)

    async def stop(self) -> None:
        task, self._task = self._task, None
        self._ready.clear()
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    async def _run(self) -> None:
        while True:
            pubsub = self._client().pubsub()
            try:
                await pubsub.subscribe(self.channel)
                self._ready.set()
                async for item in pubsub.listen():
                    if item.get("type") == "message":
                        await self._deliver(item.get("data"))
            except asyncio.CancelledError:
                raise
            except Exception:
                _logger.warning("broadcast redis listener failed; reconnecting", exc_info=True)
            finally:
                self._ready.clear()
                with contextlib.suppress(Exception):
                    await pubsub.aclose()
            await asyncio.sleep(self._reconnect_delay)

    async def _deliver(self, raw: Any) -> None:
        try:
            decoded = decode_json(raw)
            message = BroadcastMessage.from_payload(decoded)
        except (ValueError, TypeError, AttributeError):
            _logger.warning("dropping malformed broadcast message from redis")
            return
        await deliver_locally(self.hub, message)
