"""In-process broadcast drivers: ``local`` (this process's hub), ``log`` and ``null``."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from karu.broadcast.contracts import BroadcastMessage
from karu.broadcast.history import LocalHistory
from karu.reverb import ChannelHub, is_internal_event

__all__ = [
    "UNSHARED",
    "LocalDriver",
    "LogDriver",
    "NullDriver",
    "UnsharedDriver",
    "deliver_locally",
]

UNSHARED = (
    "BROADCAST_DRIVER is not set, and the default 'local' driver only reaches sockets in its own "
    "process, while the server runs several workers. Set BROADCAST_DRIVER=redis so every worker "
    "receives every broadcast, or BROADCAST_DRIVER=null to send none."
)


async def deliver_locally(hub: ChannelHub, message: BroadcastMessage) -> int:
    """Fan a message out to this process's hub subscribers; returns sockets queued for."""
    queued = 0
    for channel in message.channels:
        queued += await hub.broadcast(
            channel,
            message.event,
            message.data,
            except_socket=message.except_socket,
            seq=message.seq_for(channel),
        )
    return queued


class LocalDriver:
    """Delivers straight into this process's hub: only sockets on this node receive it.

    With ``history`` > 0 each channel keeps its last ``history`` frames in memory until
    ``history_ttl`` seconds after its last publish, frames carry ``seq`` and sockets can
    resume with ``since_seq`` (per process).
    """

    name = "local"
    in_process = True

    def __init__(self, hub: ChannelHub, *, history: int = 0, history_ttl: float = 86400.0) -> None:
        self.hub = hub
        self.history = LocalHistory(history, ttl=history_ttl) if int(history) > 0 else None
        if self.history is not None:
            hub.history = self.history

    async def publish(self, message: BroadcastMessage) -> None:
        history = self.history
        if history is not None and not is_internal_event(message.event):
            seqs = tuple(history.append(c, message.event, message.data) for c in message.channels)
            message = replace(message, seqs=seqs)
        await deliver_locally(self.hub, message)

    async def end_access(self, user: str, channel: str | None) -> None:
        """Nothing to do: there are no other nodes."""


class UnsharedDriver(LocalDriver):
    """``local`` by default in a server with several workers: refuses to publish.

    Startup can't tell whether an app broadcasts on public channels, so one that names no driver
    and registers no channel starts, and its first broadcast or socket fails instead of working
    in one worker only.
    """

    async def publish(self, message: BroadcastMessage) -> None:
        raise RuntimeError(UNSHARED)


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

    async def end_access(self, user: str, channel: str | None) -> None:
        """Nothing to do: there are no other nodes."""


class NullDriver:
    """Discards every broadcast."""

    name = "null"
    in_process = False

    async def publish(self, message: BroadcastMessage) -> None:
        del message

    async def end_access(self, user: str, channel: str | None) -> None:
        """Nothing to do: there are no other nodes."""
