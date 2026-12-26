"""Read the dates and times of a request that don't name a time zone.

An ``<input type="datetime-local">`` sends the time that a clock shows, without a zone. A page's
form means the app's ``APP_TIMEZONE``; an API client has to say which zone it means. The declared
types say which values are moments, so this follows them beside the input.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import UTC, datetime, tzinfo
from functools import lru_cache
from typing import Annotated, Any, get_args, get_origin

from annotated_types import Timezone
from pydantic import AwareDatetime, FutureDatetime, PastDatetime, RootModel, TypeAdapter

from karu._internal.annotations import (
    annotation_of,
    config_owner,
    expand_alias,
    field_infos,
    input_keys,
    union_choices,
    unwrap,
)
from karu.dates.calendar import from_wall_time

__all__ = ["Problem", "read_moments"]

# Not ``NaiveDatetime``, which asks for the time as a clock shows it.
_MOMENTS = (datetime, AwareDatetime, FutureDatetime, PastDatetime)
_DATETIME = TypeAdapter(datetime)


@dataclass(frozen=True, slots=True)
class Problem:
    """A date and time that can't be used, at the path of its field."""

    path: str
    kind: str
    """``timezone_aware``, ``skipped_time`` or ``datetime_out_of_range``."""
    value: datetime


def _is_moment(tp: Any) -> bool:
    return any(tp is moment for moment in _MOMENTS)


def _declared(tp: Any) -> Any:
    """Return the type under aliases, ``Annotated`` and ``| None``, or ``None`` if it is naive."""
    while True:
        tp = expand_alias(tp)
        if get_origin(tp) is Annotated:
            tp, *metadata = get_args(tp)
            if any(isinstance(item, Timezone) and item.tz is None for item in metadata):
                return None
        elif len(choices := union_choices(tp)) == 1:
            tp = choices[0]
        else:
            return tp


def _has_moments(tp: Any, seen: set[int]) -> bool:
    tp = _declared(tp)
    if _is_moment(tp):
        return True
    if tp is None or id(tp) in seen:
        return False
    seen.add(id(tp))
    if isinstance(tp, type) and issubclass(tp, RootModel):
        return _has_moments(field_infos(tp)["root"].annotation, seen)
    if infos := field_infos(tp):
        return any(_has_moments(annotation_of(info), seen) for info in infos.values())
    return any(_has_moments(arg, seen) for arg in get_args(tp))


@lru_cache(maxsize=512)
def _cached_has_moments(cls: Any) -> bool:
    return _has_moments(cls, set())


class _Reader:
    def __init__(self, zone: tzinfo, *, strict: bool) -> None:
        self.zone = zone
        self.strict = strict
        self.problems: list[Problem] = []

    def moment(self, value: str, path: tuple[str, ...]) -> str:
        try:
            parsed = _DATETIME.validate_python(value)
        except ValueError:
            return value  # Pydantic says what is wrong with it
        kind = None
        aware = parsed
        if parsed.tzinfo is None:
            if self.strict:
                kind = "timezone_aware"
            try:
                aware = from_wall_time(parsed, self.zone)
            except ValueError:
                kind = kind or "skipped_time"
                aware = parsed.replace(tzinfo=self.zone)
        try:
            aware.astimezone(UTC)
        except OverflowError:  # it could be stored, but never read again
            kind = "datetime_out_of_range"
        if kind:
            self.problems.append(Problem(".".join(path) or "__root__", kind, parsed))
        return aware.isoformat() if parsed.tzinfo is None else value

    def read(self, tp: Any, value: Any, path: tuple[str, ...], outer: Any = None) -> Any:
        """Return ``value`` with its moments completed; the same object if nothing changed."""
        tp = _declared(tp)
        if _is_moment(tp):
            return self.moment(value, path) if isinstance(value, str) else value
        if isinstance(tp, type) and issubclass(tp, RootModel):
            return self.read(field_infos(tp)["root"].annotation, value, path, outer)
        owner = config_owner(tp, outer)
        if infos := field_infos(tp, owner):
            return (
                self.fields(tp, infos, value, path, owner) if isinstance(value, Mapping) else value
            )
        kind, args = get_origin(tp), get_args(tp)
        if not isinstance(kind, type) or not args:
            return value
        if issubclass(kind, Mapping) and isinstance(value, Mapping):
            items = {
                key: self.read(args[-1], item, (*path, str(key)), outer)
                for key, item in value.items()
            }
            return items if any(items[key] is not value[key] for key in items) else value
        if issubclass(kind, (Sequence, AbstractSet)) and isinstance(value, list):
            fixed = kind is tuple and args[-1] is not Ellipsis  # each place has its own type
            items = [
                self.read(args[i] if fixed else args[0], item, (*path, str(i)), outer)
                if not fixed or i < len(args)
                else item
                for i, item in enumerate(value)
            ]
            return items if any(a is not b for a, b in zip(items, value, strict=True)) else value
        return value

    def fields(
        self,
        tp: Any,
        infos: Mapping[str, Any],
        value: Mapping[Any, Any],
        path: tuple[str, ...],
        outer: Any,
    ) -> Any:
        changed: dict[Any, Any] = {}
        for name, info in infos.items():
            for keys in input_keys(tp, name, info, outer):
                if keys[0] not in value:
                    continue
                if len(keys) == 1:  # an alias that is a path into the input stays as it is
                    old = value[keys[0]]
                    new = self.read(annotation_of(info), old, (*path, str(keys[0])), outer)
                    if new is not old:
                        changed[keys[0]] = new
                break
        return {**value, **changed} if changed else value


def read_moments(
    cls: Any, content: Any, zone: tzinfo, *, strict: bool
) -> tuple[Any, list[Problem]]:
    """Return ``content`` with each moment in ``zone``, and the values that can't be used.

    ``strict`` refuses a value without a zone, which is still completed, so that the model's own
    validators can compare it.
    """
    try:
        wanted = _cached_has_moments(cls)
    except TypeError:  # unhashable annotation metadata
        wanted = _has_moments(cls, set())
    if not wanted:
        return content, []
    reader = _Reader(zone, strict=strict)
    return reader.read(unwrap(cls) if isinstance(cls, type) else cls, content, ()), reader.problems
