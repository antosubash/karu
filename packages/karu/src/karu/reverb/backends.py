"""Pluggable hub backends: cluster-wide presence rosters and per-channel message history.

The hub stays the local delivery engine. A broadcast driver may attach a
:class:`PresenceBackend` (``hub.presence``) so rosters and ``member_added`` /
``member_removed`` span every node, and a :class:`HistoryBackend` (``hub.history``) so
frames carry a per-channel ``seq`` and clients can resume with ``since_seq``.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from karu.reverb.connection import ChannelMember

__all__ = [
    "MEMBER_ADDED",
    "MEMBER_REMOVED",
    "HistoryBackend",
    "HistoryWindow",
    "PresenceBackend",
    "is_internal_event",
    "window_from",
]

MEMBER_ADDED = "karu_internal:member_added"
MEMBER_REMOVED = "karu_internal:member_removed"
_INTERNAL_PREFIXES = ("karu:", "karu_internal:")


def is_internal_event(event: str) -> bool:
    """Protocol events (``karu:*`` / ``karu_internal:*``) are never sequenced or stored."""
    return event.startswith(_INTERNAL_PREFIXES)


@dataclass(frozen=True, slots=True)
class HistoryWindow:
    """What a channel's history holds after ``since_seq``.

    ``last_seq`` is the channel's latest sequence number (0 when nothing was published),
    ``frames`` the stored ``(seq, event, data)`` after ``since_seq`` in order, and
    ``complete`` is False when history no longer covers ``since_seq + 1`` (trimmed or reset).
    """

    last_seq: int
    frames: list[tuple[int, str, Any]] = field(default_factory=list)
    complete: bool = True


def window_from(
    last_seq: int, since_seq: int | None, frames: list[tuple[int, str, Any]]
) -> HistoryWindow:
    """Build a HistoryWindow and decide whether ``frames`` cover everything after since_seq."""
    if since_seq is None:
        return HistoryWindow(last_seq)
    if since_seq > last_seq:
        return HistoryWindow(last_seq, [], complete=False)
    if since_seq == last_seq:
        return HistoryWindow(last_seq)
    complete = bool(frames) and frames[0][0] == since_seq + 1 and frames[-1][0] == last_seq
    return HistoryWindow(last_seq, frames if complete else [], complete=complete)


@runtime_checkable
class PresenceBackend(Protocol):
    """Shared presence store; ``enter``/``leave`` schedule work ordered per socket entry."""

    def enter(
        self, channel: str, socket_id: str, member: ChannelMember, *, announce: bool
    ) -> asyncio.Task[Any] | None: ...

    def leave(
        self, channel: str, socket_id: str, member: ChannelMember, *, announce: bool
    ) -> asyncio.Task[Any] | None: ...

    async def members(self, channel: str) -> list[ChannelMember]: ...

    async def settle(self, key: tuple[str, str] | None = None) -> None: ...


@runtime_checkable
class HistoryBackend(Protocol):
    """Bounded per-channel history read side (the driver writes it while publishing)."""

    async def since(self, channel: str, since_seq: int | None) -> HistoryWindow: ...
