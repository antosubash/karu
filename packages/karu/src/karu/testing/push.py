"""Instance-scoped PushFake helper for asserting pushed notifications in tests."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import Any

from karu.notification.push.manager import SentPush
from karu.notification.push.message import PushMessage
from karu.reverb.access import user_key
from karu.testing._fakes import InstalledFake, swap_interceptor, track

__all__ = ["PushFake", "fake_push"]


class PushFake(InstalledFake):
    """Record what a single App pushes to its users, whether or not they have a device."""

    reads = ("pushed",)

    def __init__(self, app_or_client: Any) -> None:
        app = getattr(app_or_client, "app", app_or_client)
        super().__init__(partial(swap_interceptor, app.push), self._record)
        self._recorded: list[SentPush] = []

    def _record(self, entry: SentPush) -> None:
        self._recorded.append(entry)

    def pushed(self, user: Any = None) -> list[PushMessage]:
        """Return the messages that were pushed, to everyone or to ``user``."""
        key = None if user is None else user_key(user)
        return [e.message for e in self._recorded if key in (None, e.user_key)]

    def _matches(
        self, user: Any, predicate: Callable[[PushMessage], bool] | None
    ) -> list[PushMessage]:
        return [m for m in self.pushed(user) if predicate is None or predicate(m)]

    def assert_pushed_to(
        self, user: Any, predicate: Callable[[PushMessage], bool] | None = None
    ) -> None:
        """Assert a message, which matches ``predicate``, was pushed to ``user``."""
        if not self._matches(user, predicate):
            raise AssertionError(
                f"Expected a push message to {user!r}, got {self.pushed(user)} for that user."
            )

    def assert_not_pushed_to(
        self, user: Any, predicate: Callable[[PushMessage], bool] | None = None
    ) -> None:
        """Assert no message, or none that matches ``predicate``, was pushed to ``user``."""
        if found := self._matches(user, predicate):
            raise AssertionError(f"Expected no push message to {user!r}, got {found}.")

    def assert_nothing_pushed(self) -> None:
        """Assert no messages were pushed."""
        self.assert_count(0)

    def assert_count(self, expected: int) -> None:
        """Assert exactly ``expected`` messages were pushed, each counted once per user."""
        actual = len(self._recorded)
        if actual != expected:
            raise AssertionError(f"Expected {expected} push message(s), got {actual}.")


def fake_push(app_or_client: Any) -> PushFake:
    """Create a ``PushFake`` context manager bound to ``app_or_client``."""
    return track(app_or_client, PushFake(app_or_client), "fake_push")
