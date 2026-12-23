"""Per-App SmsManager holding the active SMS driver (zero global state)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from karu.sms.drivers import LogSmsDriver
from karu.sms.types import SmsDriver, SmsError, SmsMessage, SmsReceipt

__all__ = ["PendingSms", "SmsManager"]


@dataclass(frozen=True, slots=True)
class PendingSms:
    """Fluent builder returned by ``SmsManager.to(phone)``."""

    _manager: SmsManager
    _to: str
    _from: str | None = None
    _metadata: Mapping[str, Any] = field(default_factory=dict)

    def from_(self, sender: str) -> PendingSms:
        """Override the sender ID / phone number for this message."""
        return PendingSms(self._manager, self._to, sender, self._metadata)

    def with_metadata(self, metadata: Mapping[str, Any]) -> PendingSms:
        """Attach additional provider metadata to this message."""
        return PendingSms(self._manager, self._to, self._from, {**self._metadata, **metadata})

    async def send(self, body: str) -> SmsReceipt:
        """Send the SMS with the given text body."""
        return await self._manager.send(
            self._to,
            body,
            from_=self._from,
            metadata=self._metadata or None,
        )


class SmsManager:
    """Per-application SMS manager wrapping a single SmsDriver."""

    def __init__(
        self,
        driver: SmsDriver | None = None,
        *,
        default_from: str | None = None,
        logger: Any = None,
        drivers: Mapping[str, SmsDriver] | None = None,
    ) -> None:
        self._driver: SmsDriver = driver if driver is not None else LogSmsDriver(logger=logger)
        self._default_from: str | None = (
            default_from.strip() if isinstance(default_from, str) and default_from.strip() else None
        )
        self._drivers: dict[str, SmsDriver] = {}
        if drivers is not None:
            for drv_name, drv in drivers.items():
                self.register_driver(drv_name, drv)

    @property
    def driver(self) -> SmsDriver:
        return self._driver

    @property
    def default_from(self) -> str | None:
        return self._default_from

    def register_driver(self, name: str, driver: SmsDriver) -> None:
        """Register a named SmsDriver for ``use(name)`` lookups."""
        cleaned = name.strip().lower()
        if not cleaned:
            raise ValueError("SMS driver name must be non-empty.")
        if not isinstance(driver, SmsDriver):
            raise TypeError(f"SMS driver {cleaned!r} must implement SmsDriver.send().")
        self._drivers[cleaned] = driver

    def use(self, driver: str | SmsDriver) -> SmsManager:
        """Return a scoped SmsManager view bound to a named or explicit SmsDriver."""
        if isinstance(driver, str):
            resolved = self._drivers.get(driver.strip().lower())
            if resolved is None:
                raise SmsError(f"SMS driver {driver!r} is not registered.")
        elif isinstance(driver, SmsDriver):
            resolved = driver
        else:
            raise TypeError(
                f"SmsManager.use() expects a driver name or SmsDriver, got {type(driver).__name__}."
            )
        return SmsManager(
            resolved,
            default_from=self._default_from,
            drivers=self._drivers,
        )

    def to(self, phone: str) -> PendingSms:
        """Begin a fluent SMS send targeting ``phone``."""
        return PendingSms(self, phone)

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
