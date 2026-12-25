"""Handling of the frames a client sends: how fast they are read, and errors in ``on_message``."""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from starlette.websockets import WebSocketDisconnect

from karu._internal.errors import HttpError
from karu.reverb.connection import Connection

__all__ = ["DEFAULT_FRAMES_PER_SECOND", "FramePace", "MessageHandler", "run_message_handler"]

type MessageHandler = Callable[[Connection, dict[str, Any]], Awaitable[None] | None]

DEFAULT_FRAMES_PER_SECOND = 20.0
_BURST_SECONDS = 10.0
_logger = logging.getLogger("karu.reverb")


class FramePace:
    """Lets a client send ``per_second`` frames, or ten seconds' worth at once.

    Beyond that the server reads more slowly. No frame is lost: the client's own connection
    fills up.
    """

    def __init__(self, per_second: float) -> None:
        if not per_second > 0:
            raise ValueError("max_frames_per_second must be > 0.")
        self._per_second = per_second
        self._capacity = max(1.0, per_second * _BURST_SECONDS)
        self._left = self._capacity
        self._updated = asyncio.get_running_loop().time()
        self._warned = False

    async def wait(self, socket_id: str) -> None:
        """Wait until the next frame may be read."""
        now = asyncio.get_running_loop().time()
        self._left = min(self._capacity, self._left + (now - self._updated) * self._per_second)
        self._updated = now
        self._left -= 1
        if self._left >= 0:
            return
        if not self._warned:
            self._warned = True
            _logger.warning(
                "socket %s sends more than %g frames a second; reading it more slowly",
                socket_id,
                self._per_second,
            )
        await asyncio.sleep(-self._left / self._per_second)


async def run_message_handler(
    handler: MessageHandler, conn: Connection, message: dict[str, Any], reporter: Any
) -> dict[str, Any] | None:
    """Run ``on_message`` and return the ``karu:error`` data for the client if it failed.

    An ``HttpError`` such as ``ValidationError`` is the client's mistake. Any other
    error is reported, and its details are not sent to the client.
    """
    try:
        outcome = handler(conn, message)
        if inspect.isawaitable(outcome):
            await outcome
    except WebSocketDisconnect:
        raise
    except Exception as exc:
        if isinstance(exc, HttpError) and exc.status_code < 500:
            return {"status": exc.status_code, "message": exc.detail}
        if reporter is None:
            raise
        await reporter.report(exc, phase="websocket", socket_id=conn.socket_id)
        return {"status": 500, "message": HttpError.default_detail}
    return None
