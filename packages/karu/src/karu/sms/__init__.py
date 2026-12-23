"""Karu SMS subsystem: immutable messages, pluggable drivers, and per-App SmsManager."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from karu._internal.scope import require_app
from karu.sms.drivers import (
    LogSmsDriver,
    MemorySmsDriver,
    TelnyxSmsDriver,
    TwilioSmsDriver,
    VonageSmsDriver,
)
from karu.sms.manager import PendingSms, SmsManager
from karu.sms.phone import normalize
from karu.sms.types import SmsDriver, SmsError, SmsMessage, SmsReceipt

__all__ = [
    "LogSmsDriver",
    "MemorySmsDriver",
    "PendingSms",
    "SmsDriver",
    "SmsError",
    "SmsManager",
    "SmsMessage",
    "SmsReceipt",
    "TelnyxSmsDriver",
    "TwilioSmsDriver",
    "VonageSmsDriver",
    "normalize",
    "send",
]


async def send(
    message: SmsMessage | str,
    body: str | None = None,
    *,
    from_: str | None = None,
    metadata: Mapping[str, Any] | None = None,
) -> SmsReceipt:
    """Send an SMS using the active UnitScope's ``app.sms`` manager."""
    app = require_app("karu.sms.send")
    return await app.sms.send(message, body, from_=from_, metadata=metadata)
