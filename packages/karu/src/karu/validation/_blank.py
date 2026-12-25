"""Give a blank form field that refuses ``None`` the model's default for it.

A browser sends an empty string for a field that was not filled in, which Karu reads as
``None``. Pydantic's errors say where that was refused.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from typing import Any

from pydantic import MISSING
from pydantic import ValidationError as PydanticValidationError
from pydantic.fields import FieldInfo

from karu._internal.annotations import field_infos, input_keys, union_choices, unwrap
from karu.validation._format import is_blank_error
from karu.validation._typed import UNRESOLVED, locate_one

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


def _declarations(cls: Any, content: Any, keys: Keys, branches: dict[Any, Any]) -> list[FieldInfo]:
    """Return the fields that may read the value at ``keys``, over every union member.

    An entry of a ``dict`` or an item of a list is no field, so it has none.
    """
    found: list[FieldInfo] = []
    for depth in range(len(keys)):
        owner: Any = cls
        if depth:
            names = [str(key) for key in keys[:depth]]
            owner = locate_one(cls, content, names, branches).annotation
        if owner is UNRESOLVED:
            continue
        owner = unwrap(owner)
        rest = tuple(map(str, keys[depth:]))
        for choice in map(unwrap, union_choices(owner) or [owner]):
            for name, info in field_infos(choice).items():
                if any(tuple(map(str, k)) == rest for k in input_keys(choice, name, info)):
                    found.append(info)
    return found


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
    ``MISSING`` one, and an entry of a list or ``dict`` stay refused.
    """
    changes: dict[Keys, Any] = {}
    now_filled = set(filled)
    dropped: list[Keys] = []
    branches: dict[Any, Any] = {}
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
        optional = [
            info
            for info in _declarations(cls, content, keys, branches)
            if not info.is_required() and info.default is not MISSING
        ]
        if not optional:
            continue
        if all(info.default == "" for info in optional):
            changes[keys] = ""
            now_filled.add(path)
        else:
            changes[keys] = MISSING
            dropped.append(keys)
    if not changes:
        return None
    return replaced(content, changes), now_filled, dropped
