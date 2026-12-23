"""Core SMS message, receipt, error, and driver protocol types."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from karu._internal.errors import KaruError

__all__ = [
    "SmsDriver",
    "SmsError",
    "SmsMessage",
    "SmsReceipt",
]


class SmsError(KaruError):
    """Raised when SMS validation or provider delivery fails."""


@dataclass(frozen=True, slots=True)
class SmsMessage:
    """Immutable outbound SMS message."""

    to: str
    body: str
    from_: str | None = field(default=None, kw_only=True)
    metadata: Mapping[str, Any] = field(default_factory=dict, kw_only=True)

    def __post_init__(self) -> None:
        cleaned_to = self.to.strip() if isinstance(self.to, str) else ""
        if not cleaned_to:
            raise ValueError("SmsMessage 'to' must be a non-empty string.")
        cleaned_body = self.body if isinstance(self.body, str) else ""
        if not cleaned_body.strip():
            raise ValueError("SmsMessage 'body' must be a non-empty string.")
        object.__setattr__(self, "to", cleaned_to)
        if self.from_ is not None:
            cleaned_from = self.from_.strip()
            object.__setattr__(self, "from_", cleaned_from or None)
        object.__setattr__(self, "metadata", dict(self.metadata))


@dataclass(frozen=True, slots=True)
class SmsReceipt:
    """Provider acknowledgement returned after delivering an SMS."""

    provider: str
    message_id: str
    to: str
    status: str = "sent"
    raw: Mapping[str, Any] = field(default_factory=dict)


@runtime_checkable
class SmsDriver(Protocol):
    """Async delivery backend for outbound SMS messages."""

    async def send(self, message: SmsMessage) -> SmsReceipt: ...
