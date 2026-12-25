"""Instance-scoped NotificationFake helper for asserting sent notifications in tests."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import Any

from karu.notification.types import Notification, SentNotification
from karu.testing._fakes import InstalledFake, swap_interceptor, track

__all__ = ["NotificationFake", "fake_notifications"]


def _same_notifiable(actual: Any, expected: Any) -> bool:
    if actual is expected or actual == expected:
        return True
    actual_id = getattr(actual, "id", None)
    expected_id = getattr(expected, "id", None)
    if actual_id is not None and expected_id is not None:
        return type(actual) is type(expected) and actual_id == expected_id
    return False


class NotificationFake(InstalledFake):
    """Record notifications sent on a single App's NotificationManager without delivering them."""

    reads = ("sent",)

    def __init__(self, app_or_client: Any) -> None:
        app = getattr(app_or_client, "app", app_or_client)
        super().__init__(partial(swap_interceptor, app.notifications), self._record)
        self._recorded: list[SentNotification] = []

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
    return track(app_or_client, NotificationFake(app_or_client), "fake_notifications")
