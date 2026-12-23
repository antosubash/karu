"""Instance-scoped NotificationFake helper for asserting sent notifications in tests."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Self

from karu.notification.manager import NotificationInterceptorFn, NotificationManager
from karu.notification.types import Notification, SentNotification

__all__ = ["NotificationFake", "fake_notifications"]


def _same_notifiable(actual: Any, expected: Any) -> bool:
    if actual is expected or actual == expected:
        return True
    actual_id = getattr(actual, "id", None)
    expected_id = getattr(expected, "id", None)
    if actual_id is not None and expected_id is not None:
        return type(actual) is type(expected) and actual_id == expected_id
    return False


class NotificationFake:
    """Record notifications sent on a single App's NotificationManager without delivering them."""

    def __init__(self, app_or_client: Any) -> None:
        self._app = getattr(app_or_client, "app", app_or_client)
        self._manager: NotificationManager = self._app.notifications
        self._previous_stack: list[NotificationInterceptorFn | None] = []
        self._recorded: list[SentNotification] = []

    def __enter__(self) -> Self:
        self._previous_stack.append(self._manager.interceptor)
        self._manager.set_interceptor(self._record)
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._previous_stack:
            self._manager.set_interceptor(self._previous_stack.pop())

    async def __aenter__(self) -> Self:
        return self.__enter__()

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.__exit__(exc_type, exc, tb)

    def _record(self, entry: SentNotification) -> None:
        self._recorded.append(entry)

    def sent(
        self,
        notification_cls: type[Notification] | None = None,
    ) -> list[SentNotification]:
        """Return recorded ``SentNotification`` entries, optionally filtered by class."""
        if notification_cls is None:
            return list(self._recorded)
        return [e for e in self._recorded if isinstance(e.notification, notification_cls)]

    def _matches(
        self,
        notifiable: Any,
        notification_cls: type[Notification] | None,
        predicate: Callable[[SentNotification], bool] | None,
        channel: str | None,
    ) -> list[SentNotification]:
        hits = [e for e in self._recorded if _same_notifiable(e.notifiable, notifiable)]
        if notification_cls is not None:
            hits = [e for e in hits if isinstance(e.notification, notification_cls)]
        if channel is not None:
            hits = [e for e in hits if channel in e.channels]
        if predicate is not None:
            hits = [e for e in hits if predicate(e)]
        return hits

    def assert_sent_to(
        self,
        notifiable: Any,
        notification_cls: type[Notification] | None = None,
        predicate: Callable[[SentNotification], bool] | None = None,
        *,
        channel: str | None = None,
    ) -> None:
        """Assert a matching notification was sent to ``notifiable``."""
        if not self._matches(notifiable, notification_cls, predicate, channel):
            cls_name = notification_cls.__qualname__ if notification_cls else "any notification"
            ch_hint = f" on channel {channel!r}" if channel is not None else ""
            raise AssertionError(f"Expected {cls_name}{ch_hint} to be sent to {notifiable!r}.")

    def assert_not_sent_to(
        self,
        notifiable: Any,
        notification_cls: type[Notification] | None = None,
        predicate: Callable[[SentNotification], bool] | None = None,
        *,
        channel: str | None = None,
    ) -> None:
        """Assert no matching notification was sent to ``notifiable``."""
        if self._matches(notifiable, notification_cls, predicate, channel):
            cls_name = notification_cls.__qualname__ if notification_cls else "any notification"
            raise AssertionError(
                f"Expected {cls_name} NOT to be sent to {notifiable!r}, but it was."
            )

    def assert_nothing_sent(self) -> None:
        """Assert no notifications were sent."""
        if self._recorded:
            raise AssertionError(
                f"Expected no notifications to be sent, but {len(self._recorded)} were."
            )

    def assert_count(
        self,
        expected: int,
        notification_cls: type[Notification] | None = None,
    ) -> None:
        """Assert exactly ``expected`` notifications were sent (optionally filtered by class)."""
        actual = len(self.sent(notification_cls))
        if actual != expected:
            raise AssertionError(f"Expected {expected} notification(s) to be sent, got {actual}.")


def fake_notifications(app_or_client: Any) -> NotificationFake:
    """Create a ``NotificationFake`` context manager bound to ``app_or_client``."""
    return NotificationFake(app_or_client)
