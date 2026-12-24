"""Inertia v3 realtime live props over Karu Reverb and Broadcast."""

from __future__ import annotations

import math
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from karu.broadcast.channels import Channel, channel_name

__all__ = [
    "LIVE_EVENT_NAME",
    "LiveProp",
    "broadcast_live",
    "live",
]

LIVE_EVENT_NAME = "inertia:live"


def _normalize_channels(channel: str | Channel | Sequence[str | Channel]) -> tuple[str, ...]:
    """Validate and deduplicate one or more Reverb channel names."""
    if isinstance(channel, str):
        raw: tuple[object, ...] = (channel,)
    elif isinstance(channel, Channel):
        raw = (str(channel),)
    elif isinstance(channel, Sequence) and not isinstance(channel, (bytes, bytearray)):
        raw = tuple(channel)
    else:
        raise TypeError("Live prop channel must be a channel name or sequence of channel names.")

    if not raw:
        raise ValueError("Live prop requires at least one channel.")

    normalized: list[str] = []
    for item in raw:
        if not isinstance(item, (str, Channel)):
            raise TypeError(
                f"Live prop channel entries must be str or Channel, got {type(item).__name__}."
            )
        normalized.append(channel_name(item))

    return tuple(dict.fromkeys(normalized))


def _validate_event(event: str) -> str:
    if not isinstance(event, str):
        raise TypeError("Live prop event must be a string.")
    stripped = event.strip()
    if not stripped or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in event):
        raise ValueError(f"Invalid live prop event name: {event!r}.")
    return stripped


def _validate_throttle_ms(throttle_ms: int | None) -> int | None:
    if throttle_ms is None:
        return None
    if isinstance(throttle_ms, bool) or not isinstance(throttle_ms, (int, float)):
        raise ValueError("throttle_ms must be a non-negative integer.")
    if isinstance(throttle_ms, float):
        if not math.isfinite(throttle_ms) or not throttle_ms.is_integer():
            raise ValueError("throttle_ms must be a finite non-negative integer.")
        throttle_ms = int(throttle_ms)
    if throttle_ms < 0:
        raise ValueError("throttle_ms must be >= 0.")
    return throttle_ms


def _listener(channel: str, event: str) -> dict[str, Any]:
    """Describe a channel as Inertia's client does: its name without the prefix, and its type."""
    for kind in ("private", "presence"):
        if channel.startswith(f"{kind}-"):
            wire = {"name": channel.removeprefix(f"{kind}-"), "type": kind}
            break
    else:
        wire = {"name": channel, "type": "public"}
    return {"channel": wire, "events": [event]}


@dataclass(frozen=True, slots=True)
class LiveProp:
    """Prop evaluated on initial render and partial reloads, subscribed to Reverb live updates."""

    channels: tuple[str, ...]
    value: Any
    event: str = LIVE_EVENT_NAME
    throttle_ms: int | None = None

    def metadata(self) -> dict[str, Any]:
        """The prop's ``liveProps`` entry, in the format of Inertia's client."""
        entry: dict[str, Any] = {"listeners": [_listener(ch, self.event) for ch in self.channels]}
        if self.throttle_ms is not None:
            entry["throttle"] = self.throttle_ms
        return entry


@dataclass(frozen=True, slots=True)
class _LiveBroadcastEvent:
    channels: tuple[str, ...]
    event_name: str

    def broadcast_on(self) -> tuple[str, ...]:
        return self.channels

    def broadcast_as(self) -> str:
        return self.event_name

    def broadcast_with(self) -> dict[str, Any]:
        return {}


def live(
    channel: str | Channel | Sequence[str | Channel],
    value: Callable[[], Awaitable[Any] | Any] | Any,
    *,
    event: str = LIVE_EVENT_NAME,
    throttle_ms: int | None = None,
) -> LiveProp:
    """Wrap a value or callable as a prop the client reloads when ``event`` arrives on a channel.

    The client reloads the prop at most once per ``throttle_ms`` (by default, once a second).
    """
    channels = _normalize_channels(channel)
    valid_event = _validate_event(event)
    valid_throttle = _validate_throttle_ms(throttle_ms)
    return LiveProp(
        channels=channels,
        value=value,
        event=valid_event,
        throttle_ms=valid_throttle,
    )


async def broadcast_live(
    channel: str | Channel | Sequence[str | Channel],
    *,
    event: str = LIVE_EVENT_NAME,
    except_socket_id: str | None = None,
) -> None:
    """Tell clients to reload the ``live()`` props that listen for ``event`` on these channels."""
    from karu.broadcast import broadcast as karu_broadcast

    channels = _normalize_channels(channel)
    valid_event = _validate_event(event)
    live_event = _LiveBroadcastEvent(channels=channels, event_name=valid_event)
    await karu_broadcast(live_event, except_socket=except_socket_id)
