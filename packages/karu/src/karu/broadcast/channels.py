"""Typed broadcast channels (public / private- / presence-) and name normalization."""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

from karu.reverb import is_valid_channel_name

__all__ = ["Channel", "PresenceChannel", "PrivateChannel", "channel_name"]


@dataclass(frozen=True, slots=True)
class Channel:
    """A public channel anyone may subscribe to; ``str(channel)`` is the wire name."""

    name: str
    prefix: ClassVar[str] = ""

    def __str__(self) -> str:
        return f"{self.prefix}{self.name}"


@dataclass(frozen=True, slots=True)
class PrivateChannel(Channel):
    """A ``private-`` channel whose subscribers are authorized by a channel authorizer."""

    prefix: ClassVar[str] = "private-"


@dataclass(frozen=True, slots=True)
class PresenceChannel(Channel):
    """A ``presence-`` channel: authorized like private, and shares its member roster."""

    prefix: ClassVar[str] = "presence-"


def channel_name(channel: str | Channel) -> str:
    """Return the validated wire name for a channel (ValueError when invalid)."""
    name = str(channel) if isinstance(channel, Channel) else channel
    if not is_valid_channel_name(name):
        raise ValueError(
            f"Invalid broadcast channel {name!r}: use 1-200 ASCII letters, digits or _ - = @ , . ;"
        )
    return name
