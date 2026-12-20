"""Allowlisted queue job that publishes a prepared broadcast through the App's driver."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from karu._internal.scope import require_app
from karu.broadcast.contracts import BroadcastMessage

__all__ = ["BroadcastJob"]


@dataclass(slots=True)
class BroadcastJob:
    """JSON-only job for queued broadcasts (``broadcast_queued = True`` events)."""

    __karu_job_name__ = "karu.broadcast.publish"
    queue = "default"
    tries = 3
    backoff = (1.0, 5.0, 30.0)
    timeout = 30.0
    after_commit = True

    channels: list[str] = field(default_factory=list)
    event: str = ""
    data: dict[str, Any] = field(default_factory=dict)
    except_socket: str = ""

    @classmethod
    def from_message(cls, message: BroadcastMessage) -> BroadcastJob:
        data = message.data if isinstance(message.data, dict) else {}
        return cls(list(message.channels), message.event, data, message.except_socket or "")

    def to_message(self) -> BroadcastMessage:
        return BroadcastMessage(
            channels=tuple(self.channels),
            event=self.event,
            data=dict(self.data),
            except_socket=self.except_socket or None,
        )

    async def handle(self) -> None:
        app = require_app("karu.broadcast.publish")
        await app.broadcaster.publish_message(self.to_message())
