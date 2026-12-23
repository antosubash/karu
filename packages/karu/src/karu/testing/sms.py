"""Instance-scoped SmsFake helper for asserting sent SMS messages in tests."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Self

from karu.sms.drivers import MemorySmsDriver
from karu.sms.manager import SmsManager
from karu.sms.types import SmsMessage

__all__ = ["SmsFake", "fake_sms"]


class SmsFake:
    """Swap an App's SmsManager with a recording in-memory manager (sync or async)."""

    def __init__(self, app_or_client: Any) -> None:
        self._app = getattr(app_or_client, "app", app_or_client)
        self._driver = MemorySmsDriver()
        self._manager = SmsManager(driver=self._driver, default_from=self._app.sms.default_from)
        self._previous: SmsManager | None = None
        self._active = False

    def __enter__(self) -> Self:
        self._previous = self._app.swap_sms(self._manager)
        self._active = True
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._active:
            if self._previous is not None:
                self._app.swap_sms(self._previous)
            self._previous = None
            self._active = False

    async def __aenter__(self) -> Self:
        return self.__enter__()

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.__exit__(exc_type, exc, tb)

    def sent(self) -> list[SmsMessage]:
        """Return all recorded SmsMessage objects."""
        return list(self._driver.messages)

    def assert_sent(self, predicate: Callable[[SmsMessage], bool] | None = None) -> None:
        """Assert at least one SMS was sent (optionally matching ``predicate``)."""
        messages = self._driver.messages
        if predicate is None:
            if not messages:
                raise AssertionError("Expected at least one SMS to be sent, but none were.")
            return
        if not any(predicate(msg) for msg in messages):
            raise AssertionError("Expected an SMS matching predicate to be sent.")

    def assert_sent_to(
        self,
        phone: str,
        predicate: Callable[[SmsMessage], bool] | None = None,
    ) -> None:
        """Assert at least one SMS was sent to ``phone`` (optionally matching ``predicate``)."""
        target = phone.strip()
        matches = [m for m in self._driver.messages if m.to == target]
        if predicate is not None:
            matches = [m for m in matches if predicate(m)]
        if not matches:
            raise AssertionError(f"Expected an SMS to be sent to {target!r}.")

    def assert_nothing_sent(self) -> None:
        """Assert no SMS messages were sent."""
        if self._driver.messages:
            raise AssertionError(
                f"Expected no SMS messages to be sent, but {len(self._driver.messages)} were."
            )

    def assert_count(self, expected: int) -> None:
        """Assert exactly ``expected`` SMS messages were sent."""
        actual = len(self._driver.messages)
        if actual != expected:
            raise AssertionError(f"Expected {expected} SMS message(s) to be sent, got {actual}.")


def fake_sms(app_or_client: Any) -> SmsFake:
    """Create an ``SmsFake`` context manager bound to ``app_or_client``."""
    return SmsFake(app_or_client)
