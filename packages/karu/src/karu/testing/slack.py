"""Instance-scoped SlackFake helper for asserting sent Slack messages in tests."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Self

from karu.slack.drivers import MemorySlackDriver
from karu.slack.manager import SlackManager
from karu.slack.types import SlackMessage

__all__ = ["SlackFake", "fake_slack"]


class SlackFake:
    """Swap an App's SlackManager with a recording in-memory manager (sync or async)."""

    def __init__(self, app_or_client: Any) -> None:
        self._app = getattr(app_or_client, "app", app_or_client)
        self._driver = MemorySlackDriver()
        self._manager = SlackManager(
            driver=self._driver,
            default_channel=self._app.slack.default_channel,
        )
        self._previous: SlackManager | None = None
        self._active = False

    def __enter__(self) -> Self:
        self._previous = self._app.swap_slack(self._manager)
        self._active = True
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._active:
            if self._previous is not None:
                self._app.swap_slack(self._previous)
            self._previous = None
            self._active = False

    async def __aenter__(self) -> Self:
        return self.__enter__()

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.__exit__(exc_type, exc, tb)

    def sent(self) -> list[SlackMessage]:
        """Return all recorded SlackMessage objects."""
        return list(self._driver.messages)

    def assert_sent(self, predicate: Callable[[SlackMessage], bool] | None = None) -> None:
        """Assert at least one Slack message was sent (optionally matching ``predicate``)."""
        messages = self._driver.messages
        if predicate is None:
            if not messages:
                raise AssertionError(
                    "Expected at least one Slack message to be sent, but none were."
                )
            return
        if not any(predicate(msg) for msg in messages):
            raise AssertionError("Expected a Slack message matching predicate to be sent.")

    def assert_sent_to(
        self,
        channel: str,
        predicate: Callable[[SlackMessage], bool] | None = None,
    ) -> None:
        """Assert at least one Slack message was sent to ``channel``."""
        target = channel.strip()
        matches = [m for m in self._driver.messages if m.channel == target]
        if predicate is not None:
            matches = [m for m in matches if predicate(m)]
        if not matches:
            raise AssertionError(f"Expected a Slack message to be sent to channel {target!r}.")

    def assert_nothing_sent(self) -> None:
        """Assert no Slack messages were sent."""
        if self._driver.messages:
            raise AssertionError(
                f"Expected no Slack messages to be sent, but {len(self._driver.messages)} were."
            )

    def assert_count(self, expected: int) -> None:
        """Assert exactly ``expected`` Slack messages were sent."""
        actual = len(self._driver.messages)
        if actual != expected:
            raise AssertionError(f"Expected {expected} Slack message(s) to be sent, got {actual}.")


def fake_slack(app_or_client: Any) -> SlackFake:
    """Create a ``SlackFake`` context manager bound to ``app_or_client``."""
    return SlackFake(app_or_client)
