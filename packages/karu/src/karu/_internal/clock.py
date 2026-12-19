"""Controllable UTC clocks for scopes and deterministic tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta


class SystemClock:
    """UTC wall-clock backed by datetime.now(UTC)."""

    __slots__ = ()

    def now(self) -> datetime:
        return datetime.now(UTC)


class FrozenClock:
    """Controllable UTC clock for deterministic tests."""

    __slots__ = ("_base", "_offset")

    def __init__(self, initial: datetime | None = None) -> None:
        self._base: datetime | None = _ensure_utc(initial) if initial is not None else None
        self._offset: timedelta = timedelta(0)

    def now(self) -> datetime:
        if self._base is not None:
            return self._base + self._offset
        return datetime.now(UTC) + self._offset

    def freeze(self, moment: datetime | None = None) -> datetime:
        target = _ensure_utc(moment) if moment is not None else self.now()
        self._base = target
        self._offset = timedelta(0)
        return target

    def travel(self, target: timedelta | datetime) -> datetime:
        if isinstance(target, timedelta):
            self._offset += target
            return self.now()
        moment = _ensure_utc(target)
        if self._base is not None:
            self._offset = moment - self._base
        else:
            self._base = moment
            self._offset = timedelta(0)
        return moment

    def reset(self) -> None:
        self._base = None
        self._offset = timedelta(0)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)
