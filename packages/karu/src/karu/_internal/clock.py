"""Controllable UTC clocks for scopes and deterministic tests."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from karu._internal.protocols import Clock

__all__ = ["AppClockProxy", "FrozenClock", "SystemClock", "clock_timestamp", "ensure_utc"]


class SystemClock:
    """UTC wall-clock backed by datetime.now(UTC)."""

    __slots__ = ()

    def now(self) -> datetime:
        return datetime.now(UTC)


class AppClockProxy:
    """Delegates clock lookups to the owning App so TestClient travel/freeze applies."""

    __slots__ = ("_app",)

    def __init__(self, app: Any) -> None:
        self._app = app

    def now(self) -> datetime:
        return self._app.clock.now()


class FrozenClock:
    """Controllable UTC clock for deterministic tests."""

    __slots__ = ("_base", "_offset")

    def __init__(self, initial: datetime | None = None) -> None:
        self._base: datetime | None = ensure_utc(initial) if initial is not None else None
        self._offset: timedelta = timedelta(0)

    def now(self) -> datetime:
        if self._base is not None:
            return self._base + self._offset
        return datetime.now(UTC) + self._offset

    def freeze(self, moment: datetime | None = None) -> datetime:
        target = ensure_utc(moment) if moment is not None else self.now()
        self._base = target
        self._offset = timedelta(0)
        return target

    def travel(self, target: timedelta | datetime) -> datetime:
        if not isinstance(target, (timedelta, datetime)):
            raise TypeError(
                f"travel() expects a timedelta or datetime, got {type(target).__name__}."
            )
        if isinstance(target, timedelta):
            self._offset += target
            return self.now()
        moment = ensure_utc(target)
        if self._base is not None:
            self._offset = moment - self._base
        else:
            self._base = moment
            self._offset = timedelta(0)
        return moment

    def reset(self) -> None:
        self._base = None
        self._offset = timedelta(0)


def ensure_utc(value: datetime) -> datetime:
    """Return ``value`` as a timezone-aware UTC datetime (naive inputs assumed UTC)."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def clock_timestamp(clock: Clock | None = None) -> float:
    """Return current UTC epoch seconds from ``clock``, active UnitScope clock, or wall clock."""
    if clock is not None:
        return ensure_utc(clock.now()).timestamp()
    from karu._internal.scope import current_unit

    unit = current_unit()
    if unit is not None:
        return ensure_utc(unit.clock.now()).timestamp()
    return time.time()
