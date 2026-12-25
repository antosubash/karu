"""Instance-scoped EventFake helper for asserting dispatched events in tests."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from functools import partial
from typing import Any

from karu.event.dispatcher import Dispatcher
from karu.testing._fakes import InstalledFake, swap_interceptor

__all__ = ["EventFake"]


class EventFake(InstalledFake):
    """Record dispatched events on a single Dispatcher and restore cleanly on exit."""

    reads = ("dispatched",)

    def __init__(
        self,
        dispatcher: Dispatcher,
        *,
        except_: Sequence[type[Any]] = (),
    ) -> None:
        super().__init__(partial(swap_interceptor, dispatcher), self._intercept)
        self._except = tuple(except_)
        self._events: list[Any] = []

    def _intercept(self, event: Any) -> bool:
        self._events.append(event)
        if self._except and isinstance(event, self._except):
            # The first one: a later one is this fake itself, if it was entered twice.
            previous = next(iter(self._replaced), None)
            return True if previous is None else bool(previous(event))
        return False

    def dispatched(self, event_type: type[Any] | None = None) -> list[Any]:
        """Return recorded events, optionally filtered by ``isinstance(event, event_type)``."""
        if event_type is None:
            return list(self._events)
        return [ev for ev in self._events if isinstance(ev, event_type)]

    def assert_dispatched(
        self,
        event_type: type[Any],
        predicate: Callable[[Any], bool] | None = None,
    ) -> None:
        """Assert at least one matching event (and optionally predicate match) was dispatched."""
        matches = self.dispatched(event_type)
        if predicate is not None:
            matches = [ev for ev in matches if predicate(ev)]
        if not matches:
            detail = " matching predicate" if predicate is not None else ""
            raise AssertionError(
                f"Expected event {event_type.__qualname__}{detail} to be dispatched."
            )

    def assert_dispatched_times(self, event_type: type[Any], count: int) -> None:
        """Assert exactly ``count`` events matching ``event_type`` were dispatched."""
        actual = len(self.dispatched(event_type))
        if actual != count:
            raise AssertionError(
                f"Expected event {event_type.__qualname__} to be dispatched {count} time(s), "
                f"got {actual}."
            )

    def assert_not_dispatched(self, event_type: type[Any]) -> None:
        """Assert no event matching ``event_type`` was dispatched."""
        matches = self.dispatched(event_type)
        if matches:
            raise AssertionError(
                f"Expected event {event_type.__qualname__} not to be dispatched, "
                f"but saw {len(matches)}."
            )

    def assert_nothing_dispatched(self) -> None:
        """Assert no events at all were dispatched."""
        if self._events:
            names = ", ".join(type(ev).__qualname__ for ev in self._events)
            raise AssertionError(f"Expected no events to be dispatched, but saw: {names}.")
