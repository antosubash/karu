"""BroadcastFake: record an App's broadcasts instead of publishing them, with assertions."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Self

from karu.broadcast.channels import Channel
from karu.broadcast.contracts import BroadcastMessage

__all__ = ["BroadcastFake", "fake_broadcast"]

type EventSpec = type[Any] | str


def _matches(message: BroadcastMessage, event: EventSpec | None) -> bool:
    if event is None:
        return True
    if isinstance(event, str):
        return message.event == event
    return isinstance(message.source, event)


def _label(event: EventSpec | None) -> str:
    if event is None:
        return "any event"
    return event if isinstance(event, str) else event.__qualname__


class BroadcastFake:
    """Swap ``app.broadcaster``'s publishing for recording; restore on exit (sync or async)."""

    def __init__(self, broadcaster: Any) -> None:
        self._broadcaster = broadcaster
        self._previous: Any = None
        self._active = False
        self.messages: list[BroadcastMessage] = []
        self.queued: list[BroadcastMessage] = []

    def __enter__(self) -> Self:
        self._previous = self._broadcaster.swap_recorder(self)
        self._active = True
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._active:
            self._broadcaster.swap_recorder(self._previous)
            self._previous, self._active = None, False

    async def __aenter__(self) -> Self:
        return self.__enter__()

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.__exit__(exc_type, exc, tb)

    def record(self, message: BroadcastMessage, *, queued: bool) -> None:
        self.messages.append(message)
        if queued:
            self.queued.append(message)

    def broadcasts(
        self, event: EventSpec | None = None, *, on: str | Channel | None = None
    ) -> list[BroadcastMessage]:
        """Recorded messages, filtered by event class/name and channel."""
        wanted = str(on) if on is not None else None
        return [
            m
            for m in self.messages
            if _matches(m, event) and (wanted is None or wanted in m.channels)
        ]

    def assert_broadcast(
        self,
        event: EventSpec,
        *,
        on: str | Channel | None = None,
        times: int | None = None,
        where: Callable[[BroadcastMessage], bool] | None = None,
        queued: bool | None = None,
        except_socket: str | None = None,
    ) -> list[BroadcastMessage]:
        """Assert event (class or broadcast name) was broadcast, optionally on a channel."""
        found = self.broadcasts(event, on=on)
        if where is not None:
            found = [m for m in found if where(m)]
        if queued is not None:
            found = [m for m in found if any(m is q for q in self.queued) is queued]
        if except_socket is not None:
            found = [m for m in found if m.except_socket == except_socket]
        where_on = f" on {str(on)!r}" if on is not None else ""
        if times is None and not found:
            raise AssertionError(
                f"Expected {_label(event)} to be broadcast{where_on}; recorded: "
                f"{[(m.event, m.channels) for m in self.messages]}"
            )
        if times is not None and len(found) != times:
            raise AssertionError(
                f"Expected {_label(event)} broadcast{where_on} {times} time(s), got {len(found)}."
            )
        return found

    def assert_broadcast_on(
        self, channel: str | Channel, event: EventSpec | None = None
    ) -> list[BroadcastMessage]:
        """Assert something (or event) was broadcast on channel."""
        found = self.broadcasts(event, on=channel)
        if not found:
            raise AssertionError(f"Expected {_label(event)} to be broadcast on {str(channel)!r}.")
        return found

    def assert_not_broadcast(self, event: EventSpec, *, on: str | Channel | None = None) -> None:
        found = self.broadcasts(event, on=on)
        if found:
            raise AssertionError(f"Unexpected broadcast of {_label(event)}: {found!r}")

    def assert_nothing_broadcast(self) -> None:
        if self.messages:
            raise AssertionError(
                f"Expected no broadcasts, got {[(m.event, m.channels) for m in self.messages]}"
            )


def fake_broadcast(app_or_client: Any) -> BroadcastFake:
    """Return a BroadcastFake for an App or TestClient (use as ``with``/``async with``)."""
    app = getattr(app_or_client, "app", app_or_client)
    return BroadcastFake(app.broadcaster)
