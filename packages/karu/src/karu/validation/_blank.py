"""Give a blank form field that refuses ``None`` the model's default for it.

A browser sends an empty string for a field that was not filled in, which Karu reads as
``None``. Pydantic's errors say where that was refused.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import Any, get_args, get_origin

from pydantic import MISSING, RootModel
from pydantic import ValidationError as PydanticValidationError
from pydantic.fields import FieldInfo

from karu._internal.annotations import (
    annotation_of,
    config_owner,
    field_infos,
    input_keys,
    union_choices,
    unwrap,
)
from karu.validation._format import is_blank_error

__all__ = ["Keys", "replaced", "with_defaults"]

type Keys = tuple[str | int, ...]
"""The keys and indexes that lead to a value, which may themselves contain dots."""


def _keys_of(content: Any, loc: Iterable[str | int]) -> Keys | None:
    """Follow a Pydantic location through the input, past the labels of unions."""
    keys: list[str | int] = []
    node = content
    for segment in loc:
        if (isinstance(node, Mapping) and segment in node) or (
            isinstance(node, list) and isinstance(segment, int) and 0 <= segment < len(node)
        ):
            node = node[segment]
        else:
            continue
        keys.append(segment)
    return tuple(keys) if keys and node in (None, "") else None


def _field_at(tp: Any, keys: tuple[str, ...], outer: Any = None) -> FieldInfo | None:
    """Return the field that reads the value at ``keys``, or ``None`` if there is none.

    It follows the declared types only, and stops at a union: which member reads the input
    is for Pydantic to say, so a blank field inside one stays as it is.
    """
    tp = unwrap(tp)
    if union_choices(tp):
        return None
    if isinstance(tp, type) and issubclass(tp, RootModel):
        return _field_at(field_infos(tp)["root"].annotation, keys, outer)
    outer = config_owner(tp, outer)
    for name, info in field_infos(tp, outer).items():
        for path in input_keys(tp, name, info, outer):
            if keys[: len(path)] == tuple(map(str, path)):
                rest = keys[len(path) :]
                return _field_at(annotation_of(info), rest, outer) if rest else info
    args = get_args(tp)
    kind = get_origin(tp)
    if len(keys) > 1 and isinstance(kind, type) and args:
        if issubclass(kind, Mapping):
            return _field_at(args[-1], keys[1:], outer)
        if issubclass(kind, (Sequence, AbstractSet)):
            fixed = kind is tuple and args[-1] is not Ellipsis  # each place has its own type
            place = keys[0] if fixed else "0"
            if not place.isdecimal() or int(place) >= len(args):
                return None  # a validator made the tuple from something else
            return _field_at(args[int(place)], keys[1:], outer)
    return None


def replaced(content: Any, changes: Mapping[Keys, Any]) -> Any:
    """Return a copy of the input with the changes; ``MISSING`` removes a key.

    Each list and dict on the way is copied once, however many of its values change.
    """
    copies: dict[Keys, Any] = {}

    def copy_of(node: Any) -> Any:
        return list(node) if isinstance(node, list) else dict(node)

    root = copy_of(content)
    copies[()] = root
    for keys, value in changes.items():
        node = root
        for depth, key in enumerate(keys[:-1], 1):
            if (inner := copies.get(keys[:depth])) is None:
                inner = copies[keys[:depth]] = node[key] = copy_of(node[key])
            node = inner
        if value is MISSING:
            node.pop(keys[-1], None)
        else:
            node[keys[-1]] = value
    return root


def with_defaults(
    cls: Any,
    content: Any,
    blanks: Collection[str],
    filled: Collection[str],
    exc: PydanticValidationError,
) -> tuple[Any, set[str], list[Keys]] | None:
    """Return the input with blank fields read as their defaults, or ``None`` if none are.

    Where the default is ``""`` the field gets the client's own ``""``, so it counts as sent.
    Otherwise, or when the type refuses ``""`` too, it is left out. A required field, a
    ``MISSING`` one, an entry of a list or ``dict``, and a field inside a union stay refused.
    """
    changes: dict[Keys, Any] = {}
    now_filled = set(filled)
    dropped: list[Keys] = []
    for err in exc.errors(include_url=False):
        keys = _keys_of(content, err["loc"])
        if keys is None or isinstance(keys[-1], int):
            continue
        path = ".".join(map(str, keys))
        if err["input"] == "" and path in filled:  # the default itself may not fit
            changes[keys] = MISSING
            dropped.append(keys)
            continue
        blank = err["input"] is None and is_blank_error(err["type"], None)
        if not blank or path not in blanks:
            continue
        info = _field_at(cls, tuple(map(str, keys)))
        if info is None or info.is_required() or info.default is MISSING:
            continue
        if info.default == "":
            changes[keys] = ""
            now_filled.add(path)
        else:
            changes[keys] = MISSING
            dropped.append(keys)
    if not changes:
        return None
    return replaced(content, changes), now_filled, dropped
