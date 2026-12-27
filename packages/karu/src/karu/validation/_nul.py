"""Find the texts with a NUL character that a client sent, which PostgreSQL can't store."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any

from karu.validation._moments import Problem

__all__ = ["may_have_nul", "nul_problems"]


def may_have_nul(raw: bytes) -> bool:
    """Return False if JSON surely has none, without looking at each value."""
    return b"\\u0000" in raw


def nul_problems(value: Any, path: tuple[str, ...] = ()) -> Iterator[Problem]:
    """Yield each text and key with a NUL character, also where the model ignores it."""
    if isinstance(value, str):
        if "\x00" in value:
            yield Problem(".".join(path) or "__root__", "nul_character", value)
    elif isinstance(value, Mapping):
        for key, item in value.items():
            at = (*path, str(key).replace("\x00", ""))
            if isinstance(key, str) and "\x00" in key:
                yield Problem(".".join(at) or "__root__", "nul_character", key)
            if not isinstance(item, (int, float)):
                yield from nul_problems(item, at)
    elif isinstance(value, (list, tuple, set, frozenset)):
        for index, item in enumerate(value):
            if not isinstance(item, (int, float)):
                yield from nul_problems(item, (*path, str(index)))
