"""Core Slack message, Block Kit helpers, receipt, error, and driver protocol types."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from karu._internal.errors import KaruError

__all__ = [
    "SlackDriver",
    "SlackError",
    "SlackMessage",
    "SlackReceipt",
    "context_block",
    "divider_block",
    "header_block",
    "section_block",
]


class SlackError(KaruError):
    """Raised when Slack message validation or delivery fails."""


def section_block(
    text: str,
    *,
    markdown: bool = True,
    accessory: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a Slack Block Kit ``section`` block."""
    block: dict[str, Any] = {
        "type": "section",
        "text": {
            "type": "mrkdwn" if markdown else "plain_text",
            "text": text,
        },
    }
    if accessory is not None:
        block["accessory"] = dict(accessory)
    return block


def header_block(text: str) -> dict[str, Any]:
    """Build a Slack Block Kit ``header`` block."""
    return {
        "type": "header",
        "text": {
            "type": "plain_text",
            "text": text,
        },
    }


def divider_block() -> dict[str, Any]:
    """Build a Slack Block Kit ``divider`` block."""
    return {"type": "divider"}


def context_block(*elements: str | dict[str, Any], markdown: bool = True) -> dict[str, Any]:
    """Build a Slack Block Kit ``context`` block from strings or raw element dicts."""
    text_type = "mrkdwn" if markdown else "plain_text"
    items: list[dict[str, Any]] = [
        {"type": text_type, "text": el} if isinstance(el, str) else dict(el) for el in elements
    ]
    return {"type": "context", "elements": items}


@dataclass(frozen=True, slots=True)
class SlackMessage:
    """Immutable JSON-only outbound Slack message."""

    text: str = ""
    channel: str | None = field(default=None, kw_only=True)
    blocks: tuple[dict[str, Any], ...] = field(default=(), kw_only=True)
    username: str | None = field(default=None, kw_only=True)
    thread_ts: str | None = field(default=None, kw_only=True)

    def __post_init__(self) -> None:
        if not isinstance(self.text, str):
            raise ValueError("SlackMessage 'text' must be a string.")
        blocks_tuple = tuple(dict(b) for b in self.blocks)
        if not self.text.strip() and not blocks_tuple:
            raise ValueError("SlackMessage requires non-empty 'text' or at least one block.")
        object.__setattr__(self, "blocks", blocks_tuple)
        if self.channel is not None:
            cleaned = self.channel.strip()
            object.__setattr__(self, "channel", cleaned or None)
        if self.username is not None:
            cleaned_user = self.username.strip()
            object.__setattr__(self, "username", cleaned_user or None)
        if self.thread_ts is not None:
            cleaned_ts = self.thread_ts.strip()
            object.__setattr__(self, "thread_ts", cleaned_ts or None)

    def to_payload(self, *, default_channel: str | None = None) -> dict[str, Any]:
        """Serialize this SlackMessage to a JSON-compatible Slack payload dict."""
        payload: dict[str, Any] = {}
        channel = self.channel or default_channel
        if channel:
            payload["channel"] = channel
        if self.text:
            payload["text"] = self.text
        if self.blocks:
            payload["blocks"] = [dict(b) for b in self.blocks]
        if self.username:
            payload["username"] = self.username
        if self.thread_ts:
            payload["thread_ts"] = self.thread_ts
        return payload


@dataclass(frozen=True, slots=True)
class SlackReceipt:
    """Acknowledgement returned after delivering a Slack message."""

    provider: str
    message_id: str
    channel: str | None = None
    ts: str | None = None
    raw: Mapping[str, Any] = field(default_factory=dict)


@runtime_checkable
class SlackDriver(Protocol):
    """Async delivery backend for outbound Slack messages."""

    async def send(self, message: SlackMessage) -> SlackReceipt: ...
