"""In-process broadcast drivers: ``local`` (this process's hub), ``log`` and ``null``."""

from __future__ import annotations

from typing import Any

from karu.broadcast.contracts import BroadcastMessage
from karu.reverb import ChannelHub

__all__ = ["LocalDriver", "LogDriver", "NullDriver", "deliver_locally"]


async def deliver_locally(hub: ChannelHub, message: BroadcastMessage) -> int:
    """Fan a message out to this process's hub subscribers; returns sockets queued for."""
    queued = 0
    for channel in message.channels:
        queued += await hub.broadcast(
            channel, message.event, message.data, except_socket=message.except_socket
        )
    return queued


class LocalDriver:
    """Delivers straight into this process's hub: only sockets on this node receive it."""

    name = "local"
    in_process = True

    def __init__(self, hub: ChannelHub) -> None:
        self.hub = hub

    async def publish(self, message: BroadcastMessage) -> None:
        await deliver_locally(self.hub, message)


class LogDriver:
    """Logs each broadcast (``broadcast.published``) instead of delivering it."""

    name = "log"
    in_process = False

    def __init__(self, logger: Any) -> None:
        self._logger = logger

    async def publish(self, message: BroadcastMessage) -> None:
        self._logger.info(
            "broadcast.published",
            channels=list(message.channels),
            broadcast_event=message.event,
            except_socket=message.except_socket,
        )


class NullDriver:
    """Discards every broadcast."""

    name = "null"
    in_process = False

    async def publish(self, message: BroadcastMessage) -> None:
        del message
