"""Inertia v3 realtime live props over Karu Reverb and Broadcast."""

from __future__ import annotations

import math
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from karu.broadcast.channels import Channel
from karu.reverb._authorize import is_valid_channel_name

__all__ = [
    "LIVE_EVENT_NAME",
    "LiveProp",
    "broadcast_live",
    "live",
]

LIVE_EVENT_NAME = "karu:inertia:live"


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
        if isinstance(item, Channel):
            name = str(item)
        elif isinstance(item, str):
            name = item
        else:
            raise TypeError(
                f"Live prop channel entries must be str or Channel, got {type(item).__name__}."
            )
        if not is_valid_channel_name(name):
            raise ValueError(f"Invalid live prop channel name: {name!r}.")
        normalized.append(name)

    return tuple(dict.fromkeys(normalized))


def _validate_event(event: str) -> str:
    if not isinstance(event, str):
        raise TypeError("Live prop event must be a string.")
    stripped = event.strip()
    if not stripped or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in event):
        raise ValueError(f"Invalid live prop event name: {event!r}.")
    return stripped


def _validate_throttle_ms(throttle_ms: int) -> int:
    if isinstance(throttle_ms, bool) or not isinstance(throttle_ms, (int, float)):
        raise ValueError("throttle_ms must be a non-negative integer.")
    if isinstance(throttle_ms, float):
        if not math.isfinite(throttle_ms) or not throttle_ms.is_integer():
            raise ValueError("throttle_ms must be a finite non-negative integer.")
        throttle_ms = int(throttle_ms)
    if throttle_ms < 0:
        raise ValueError("throttle_ms must be >= 0.")
    return throttle_ms


@dataclass(frozen=True, slots=True)
class LiveProp:
    """Prop evaluated on initial render and partial reloads, subscribed to Reverb live updates."""

    channels: tuple[str, ...]
    value: Any
    event: str = LIVE_EVENT_NAME
    throttle_ms: int = 0


@dataclass(frozen=True, slots=True)
class _LiveBroadcastEvent:
    channels: tuple[str, ...]
    event_name: str
    props: tuple[str, ...] | None = None

    def broadcast_on(self) -> tuple[str, ...]:
        return self.channels

    def broadcast_as(self) -> str:
        return self.event_name

    def broadcast_with(self) -> dict[str, Any]:
        return {"props": list(self.props) if self.props is not None else None}


def live(
    channel: str | Channel | Sequence[str | Channel],
    value: Callable[[], Awaitable[Any] | Any] | Any,
    *,
    event: str = LIVE_EVENT_NAME,
    throttle_ms: int = 0,
) -> LiveProp:
    """Wrap a value or callable as a realtime Inertia live prop subscribed to Reverb channel(s)."""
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
    props: Sequence[str] | None = None,
    except_socket_id: str | None = None,
) -> None:
    """Broadcast a live-prop invalidation event on the active App's broadcaster."""
    from karu.broadcast import broadcast as karu_broadcast

    channels = _normalize_channels(channel)
    valid_event = _validate_event(event)
    prop_names: tuple[str, ...] | None = None
    if props is not None:
        if isinstance(props, (str, bytes, bytearray)):
            raise TypeError("props must be a sequence of prop names, not a string or bytes.")
        cleaned: list[str] = []
        for prop in props:
            if not isinstance(prop, str) or not prop.strip():
                raise ValueError(f"Invalid live prop name: {prop!r}.")
            cleaned.append(prop)
        prop_names = tuple(dict.fromkeys(cleaned))

    live_event = _LiveBroadcastEvent(
        channels=channels,
        event_name=valid_event,
        props=prop_names,
    )
    await karu_broadcast(live_event, except_socket=except_socket_id)
