"""Per-App SmsManager holding the active SMS driver (zero global state)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from karu.sms.drivers import LogSmsDriver
from karu.sms.types import SmsDriver, SmsMessage, SmsReceipt

__all__ = ["SmsManager"]


class SmsManager:
    """Per-application SMS manager wrapping a single SmsDriver."""

    def __init__(
        self,
        driver: SmsDriver | None = None,
        *,
        default_from: str | None = None,
        logger: Any = None,
    ) -> None:
        self._driver: SmsDriver = driver if driver is not None else LogSmsDriver(logger=logger)
        self._default_from: str | None = (
            default_from.strip() if isinstance(default_from, str) and default_from.strip() else None
        )

    @property
    def driver(self) -> SmsDriver:
        return self._driver

    @property
    def default_from(self) -> str | None:
        return self._default_from

    def swap_driver(self, driver: SmsDriver) -> SmsDriver:
        """Replace the active SmsDriver and return the previous one."""
        previous = self._driver
        self._driver = driver
        return previous

    async def send(
        self,
        message: SmsMessage | str,
        body: str | None = None,
        *,
        from_: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> SmsReceipt:
        """Send an ``SmsMessage`` or ``(to, body)`` through the configured driver."""
        if isinstance(message, SmsMessage):
            resolved = message
            if resolved.from_ is None and (from_ is not None or self._default_from is not None):
                resolved = replace(resolved, from_=from_ or self._default_from)
            if metadata:
                merged = {**resolved.metadata, **metadata}
                resolved = replace(resolved, metadata=merged)
        else:
            if body is None:
                raise TypeError("send(to, body) requires 'body' when passing a recipient string.")
            resolved = SmsMessage(
                to=message,
                body=body,
                from_=from_ if from_ is not None else self._default_from,
                metadata=metadata or {},
            )
        return await self._driver.send(resolved)
