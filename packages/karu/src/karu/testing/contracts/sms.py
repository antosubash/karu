"""Reusable backend-agnostic contract suite for ``karu.sms.SmsDriver`` drivers."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from karu.sms.types import SmsDriver, SmsMessage, SmsReceipt
from karu.testing.contracts._helpers import require_capability as check

__all__ = ["contract_sms_driver"]


async def contract_sms_driver(
    driver: SmsDriver,
    *,
    inspect_sent: Callable[[], Sequence[SmsMessage]] | None = None,
) -> None:
    """Verify ``SmsDriver.send()`` returns valid receipts and delivers messages cleanly."""
    check(isinstance(driver, SmsDriver), "driver must satisfy karu.sms.SmsDriver")

    first = SmsMessage(to="+15550001111", body="Contract SMS one.")
    r1 = await driver.send(first)
    check(isinstance(r1, SmsReceipt), "send() must return an SmsReceipt")
    check(bool(r1.provider), "receipt.provider must be non-empty")
    check(r1.to == "+15550001111", "receipt.to mismatch")

    second = SmsMessage(
        to="+15550002222",
        body="Contract SMS two.",
        from_="+15559990000",
        metadata={"tag": "contract"},
    )
    r2 = await driver.send(second)
    check(isinstance(r2, SmsReceipt), "second send() must return an SmsReceipt")
    check(r2.to == "+15550002222", "second receipt.to mismatch")

    if inspect_sent is not None:
        recorded = list(inspect_sent())
        check(len(recorded) >= 2, "inspect_sent() must return at least 2 recorded SMS messages")
        tail = recorded[-2:]
        check(tail[0].to == "+15550001111", "first recorded SMS recipient mismatch")
        check(tail[0].body == "Contract SMS one.", "first recorded SMS body mismatch")
        check(tail[1].to == "+15550002222", "second recorded SMS recipient mismatch")
        check(tail[1].from_ == "+15559990000", "second recorded SMS sender mismatch")
        check(tail[1].metadata.get("tag") == "contract", "second recorded SMS metadata mismatch")
