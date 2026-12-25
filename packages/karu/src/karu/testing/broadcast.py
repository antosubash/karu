"""BroadcastFake: record an App's broadcasts instead of publishing them, with assertions."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from karu.broadcast.channels import Channel
from karu.broadcast.contracts import BroadcastMessage
from karu.reverb.access import user_key
from karu.testing._fakes import InstalledFake, track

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


class BroadcastFake(InstalledFake):
    """Swap ``app.broadcaster``'s publishing for recording; restore on exit (sync or async)."""

    reads = ("broadcasts", "messages", "queued")

    def __init__(self, broadcaster: Any) -> None:
        super().__init__(broadcaster.swap_recorder, self)
        self._messages: list[BroadcastMessage] = []
        self._queued: list[BroadcastMessage] = []
        self._ended_access: list[tuple[str, str | None]] = []

    @property
    def messages(self) -> list[BroadcastMessage]:
        """Every recorded broadcast."""
        return self._messages

    @property
    def queued(self) -> list[BroadcastMessage]:
        """The recorded broadcasts that would have gone through the queue."""
        return self._queued

    def record(self, message: BroadcastMessage, *, queued: bool) -> None:
        self._messages.append(message)
        if queued:
            self._queued.append(message)

    def record_ended_access(self, user: str, channel: str | None) -> None:
        self._ended_access.append((user, channel))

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

    def assert_disconnected(self, user: Any) -> None:
        """Assert the user's sockets were closed, as after a logout or ``disconnect_user()``."""
        if (user_key(user), None) not in self._ended_access:
            raise AssertionError(f"Expected {user!r} to be disconnected.")

    def assert_removed_from(self, channel: str | Channel, user: Any) -> None:
        """Assert ``remove_from_channel()`` was called for the user."""
        if (user_key(user), str(channel)) not in self._ended_access:
            raise AssertionError(f"Expected {user!r} to be removed from {str(channel)!r}.")

    def assert_nothing_broadcast(self) -> None:
        if self.messages:
            raise AssertionError(
                f"Expected no broadcasts, got {[(m.event, m.channels) for m in self.messages]}"
            )


def fake_broadcast(app_or_client: Any) -> BroadcastFake:
    """Return a BroadcastFake for an App or TestClient (use as ``with``/``async with``)."""
    app = getattr(app_or_client, "app", app_or_client)
    return track(app_or_client, BroadcastFake(app.broadcaster), "fake_broadcast")
