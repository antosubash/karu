"""Shared helpers for Karu's reusable contract test suites."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from typing import Any

__all__ = ["FrameRecorder", "require_capability", "until"]


def require_capability(cond: bool, message: str) -> None:
    """Raise AssertionError with ``message`` when a contract condition fails."""
    if not cond:
        raise AssertionError(message)


class FrameRecorder:
    """A stand-in socket that keeps the frames a hub sends it."""

    def __init__(self) -> None:
        self.frames: list[dict[str, Any]] = []

    async def send_json(self, payload: dict[str, Any]) -> None:
        self.frames.append(payload)

    def events(self, name: str) -> list[Any]:
        return [f.get("data") for f in self.frames if f.get("event") == name]


async def until(hubs: Sequence[Any], predicate: Callable[[], bool], timeout: float = 3.0) -> bool:
    """Flush ``hubs`` until ``predicate`` holds; False when ``timeout`` seconds pass first."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        for hub in hubs:
            await hub.flush()
        if predicate():
            return True
        if loop.time() >= deadline:
            return False
        await asyncio.sleep(0.01)
