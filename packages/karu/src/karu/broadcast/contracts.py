"""Broadcasting protocols: events that declare channels, drivers, and the wire message."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from karu.broadcast.channels import Channel

__all__ = ["BroadcastDriver", "BroadcastMessage", "BroadcastsOn"]


@runtime_checkable
class BroadcastsOn(Protocol):
    """An event that broadcasts when dispatched: return its channels from ``broadcast_on``.

    Optional members (looked up with ``getattr``):

    - ``broadcast_as() -> str``: event name clients listen for (default: class name);
    - ``broadcast_with() -> Mapping[str, Any]``: payload (default: the event's JSON fields);
    - ``broadcast_when() -> bool``: return False to skip;
    - ``broadcast_queued: bool`` class attribute: True publishes from a queue job;
      False/absent publishes synchronously after commit;
    - ``broadcast_queue`` / ``broadcast_connection``: queue name / connection for queued ones.
    """

    def broadcast_on(self) -> Sequence[str | Channel]: ...


@dataclass(frozen=True, slots=True)
class BroadcastDispatched:
    """Dispatched after a broadcast message is published through the driver."""

    channels: tuple[str, ...]
    event_name: str
    driver: str


@dataclass(frozen=True, slots=True)
class BroadcastMessage:
    """A prepared broadcast: wire channel names, event name, JSON payload, excluded socket.

    ``seqs`` is filled in by a driver with history enabled (never part of the wire payload).
    """

    channels: tuple[str, ...]
    event: str
    data: Any = None
    except_socket: str | None = None
    source: Any = field(default=None, compare=False, repr=False)
    seqs: tuple[int, ...] = field(default=(), compare=False)
    """Per-channel sequence numbers (aligned with ``channels``) when history is enabled."""

    def seq_for(self, channel: str) -> int | None:
        """The sequence number assigned to ``channel``, or None when unsequenced."""
        if len(self.seqs) != len(self.channels):
            return None
        return self.seqs[self.channels.index(channel)]

    def to_payload(self) -> dict[str, Any]:
        return {
            "channels": list(self.channels),
            "event": self.event,
            "data": self.data,
            "socket": self.except_socket,
        }

    @classmethod
    def from_payload(cls, raw: Mapping[str, Any]) -> BroadcastMessage:
        channels = raw.get("channels")
        socket = raw.get("socket")
        if not isinstance(channels, list) or not isinstance(raw.get("event"), str):
            raise ValueError("Malformed broadcast message payload.")
        return cls(
            channels=tuple(str(c) for c in channels),
            event=str(raw["event"]),
            data=raw.get("data"),
            except_socket=socket if isinstance(socket, str) and socket else None,
        )


@runtime_checkable
class BroadcastDriver(Protocol):
    """Publishes a message to subscribers (``local`` hub, ``redis`` pub/sub, ``log``, ``null``)."""

    name: str

    async def publish(self, message: BroadcastMessage) -> None: ...

    async def end_access(self, user: str, channel: str | None) -> None:
        """Call ``hub.end_access(user, channel)`` on the other nodes; this one already did."""
        ...
