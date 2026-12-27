"""Find what the client sent that no database column can hold.

PostgreSQL has no text with a NUL character, and no integer column holds more than 64 bits.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterator, Mapping
from itertools import islice
from typing import Any

from pydantic.fields import FieldInfo

from karu._internal.annotations import iter_types
from karu.validation._moments import Problem
from karu.validation._typed import UNRESOLVED, Source, as_plain, locate_one, read_validated

__all__ = ["may_be_unstorable", "unstorable_values"]

# A 64-bit number has up to 19 digits, and Pydantic takes one with underscores from a string.
_DOUBTFUL_JSON_RE = re.compile(rb"\\u0000|[0-9][0-9_]{18}")
_LONG_NUMBER_RE = re.compile(r"\s*[+-]?[0-9][0-9_]{18,}(?:\.0*)?\s*")

# Each doubtful value is looked up in the model, which takes some 50 microseconds.
_MAX_LOOKUPS = 1000

type _Path = tuple[str, ...]


def may_be_unstorable(raw: bytes) -> bool:
    """Return False if JSON surely has no such value, without looking at each one."""
    return _DOUBTFUL_JSON_RE.search(raw) is not None


def _is_64_bit(value: int) -> bool:
    return -(2**63) <= value < 2**63


def _doubtful(value: Any, path: _Path = ()) -> Iterator[tuple[_Path, Any]]:
    """Yield the texts, keys and numbers in the input that may be a problem."""
    if isinstance(value, str):
        if "\x00" in value or (len(value) > 18 and _LONG_NUMBER_RE.fullmatch(value)):
            yield path, value
    elif type(value) is int:
        if not _is_64_bit(value):
            yield path, value
    elif isinstance(value, Mapping):
        for key, item in value.items():
            at = (*path, str(key))
            if "\x00" in at[-1]:
                yield at, at[-1]
            yield from _doubtful(item, at)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            if type(item) is not int or not _is_64_bit(item):
                yield from _doubtful(item, (*path, str(index)))


def _sets_limit(parts: Collection[Any], *names: str) -> bool:
    limits = [part for part in parts if not isinstance(part, type)]
    return any(getattr(limit, name, None) is not None for limit in limits for name in names)


def _is_out_of_range(value: Any, annotation: Any) -> bool:
    """Return True for more than 64 bits in an ``int`` field that sets no such limit itself."""
    if type(value) is not int or _is_64_bit(value) or annotation is UNRESOLVED:
        return False
    parts = list(iter_types(annotation))
    parts += [item for part in parts if isinstance(part, FieldInfo) for item in part.metadata]
    return int in parts and not _sets_limit(parts, *(("le", "lt") if value > 0 else ("ge", "gt")))


def unstorable_values(cls: Any, validated: Any, submitted: Source) -> Iterator[Problem]:
    """Yield the texts with a NUL character and the numbers of more than 64 bits that were sent.

    What counts is the value that the handler receives, so one that the model ignores or cleans
    is no problem. Neither is a large number where the model declares no ``int``, since decimals
    and JSON columns have no such limit. ``validated`` is ``UNRESOLVED`` if there is no model.
    """
    branches: dict[tuple[str, ...], Any] = {}
    for sent_at, sent in islice(_doubtful(submitted.data), _MAX_LOOKUPS):
        target = locate_one(cls, submitted, sent_at, branches)
        received = target.final_value(validated, {})
        if received is UNRESOLVED:  # inside an ``Any``, or in a field that the model lacks
            received = read_validated(validated, target.names)
        path = ".".join(sent_at).replace("\x00", "") or "__root__"
        if isinstance(sent, str) and "\x00" in sent:
            is_key = bool(sent_at) and sent is sent_at[-1]
            if received is UNRESOLVED:
                found = validated is UNRESOLVED
            else:
                found = is_key or "\x00" in str(as_plain(received))
            if found:
                yield Problem(path, "nul_character", sent)
        elif _is_out_of_range(received, target.annotation):
            yield Problem(path, "int_out_of_range", received)
