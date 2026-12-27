"""Find what no database column can hold in input that is otherwise valid.

PostgreSQL has no text with a NUL character, and no integer column holds more than 64 bits.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import Any

from pydantic import Secret, SecretStr
from pydantic.fields import FieldInfo

from karu._internal.annotations import annotation_of, field_infos, iter_types
from karu.validation._moments import Problem
from karu.validation._typed import UNRESOLVED, field_values, item_type, locate_one, structure

__all__ = ["may_be_unstorable", "unstorable_values"]

# A 64-bit number has up to 19 digits, and Pydantic takes one with underscores from a string.
_DOUBTFUL_JSON_RE = re.compile(rb"\\u0000|[0-9][0-9_]{18}")

type _Found = tuple[tuple[str, ...], str, Any]


def may_be_unstorable(raw: bytes) -> bool:
    """Return False if JSON surely has no such value, without looking at each one."""
    return _DOUBTFUL_JSON_RE.search(raw) is not None


def _has_limit(parts: Collection[Any], *names: str) -> bool:
    return any(
        getattr(part, name, None) is not None
        for part in parts
        if not isinstance(part, type)
        for name in names
    )


def _is_out_of_range(value: int, annotation: Any) -> bool:
    """Return True for more than 64 bits, unless the field sets that limit itself."""
    if -(2**63) <= value < 2**63:
        return False
    parts = list(iter_types(annotation))
    parts += [item for part in parts if isinstance(part, FieldInfo) for item in part.metadata]
    return int in parts and not _has_limit(parts, *(("le", "lt") if value > 0 else ("ge", "gt")))


def _search(value: Any, annotation: Any, names: tuple[str, ...]) -> Iterator[_Found]:
    """Yield what is wrong with each value, under the names of the model's fields."""
    if isinstance(value, (Secret, SecretStr)):
        value = value.get_secret_value()
    if isinstance(value, str):
        if "\x00" in value:
            yield names, "nul_character", value
    elif type(value) is int:
        if _is_out_of_range(value, annotation):
            yield names, "int_out_of_range", value
    elif isinstance(value, Mapping):
        declared = structure(annotation)
        infos = field_infos(declared)  # of a TypedDict
        for key, item in value.items():
            at = (*names, str(key))
            if isinstance(key, str) and "\x00" in key:
                yield at, "nul_character", key
            info = infos.get(key)
            tp = annotation_of(info) if info else item_type(declared, at[-1])
            yield from _search(item, tp, at)
    elif infos := field_infos(type(value)):
        for name, item in field_values(value).items():
            info = infos.get(name)
            at = names if name == "root" and hasattr(value, "root") else (*names, name)
            yield from _search(item, annotation_of(info) if info else UNRESOLVED, at)
    elif isinstance(value, (Sequence, AbstractSet)) and not isinstance(value, (bytes, bytearray)):
        declared = structure(annotation)
        ordered = isinstance(value, Sequence)
        for index, item in enumerate(value):
            at = (*names, str(index)) if ordered else names
            yield from _search(item, item_type(declared, str(index)), at)


def unstorable_values(cls: Any, value: Any, submitted: Any) -> Iterator[Problem]:
    """Yield the texts with a NUL character and the numbers of more than 64 bits in ``value``.

    That is the validated model, or the input when it has other errors. The paths are those of
    ``submitted``. A number counts only where the model declares an ``int``, since JSON columns
    and decimals have no such limit.
    """
    for names, kind, found in _search(value, cls, ()):
        path = locate_one(cls, submitted, names).path if names else ""
        yield Problem(path.replace("\x00", "") or "__root__", kind, found)
