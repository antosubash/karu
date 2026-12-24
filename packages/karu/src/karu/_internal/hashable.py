"""Keys for sets and dicts of values that may not be hashable."""

from __future__ import annotations

from collections.abc import Hashable
from typing import Any

__all__ = ["hashable_key"]


def hashable_key(value: Any) -> Hashable:
    """Return the value itself, or its ``repr()`` when it can't be hashed."""
    try:
        hash(value)
    except TypeError:
        return repr(value)
    return value
