"""JSON path resolution for test assertions (dotted strings with ``\\.`` escapes, or lists)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

__all__ = [
    "JsonPath",
    "contains_fragment",
    "format_path",
    "is_json_subset",
    "resolve_path",
    "split_path",
]

#: ``"data.items.0.id"``, ``r"errors.lines\\.1\\.account_id"``, or ``["errors", "lines.1.id"]``.
type JsonPath = str | Sequence[str | int]


def split_path(path: JsonPath) -> list[str | int]:
    """Split a dotted path honouring ``\\.`` escapes; a list/tuple path is used verbatim."""
    if not isinstance(path, str):
        return list(path)
    segments: list[str | int] = []
    current: list[str] = []
    escaped = False
    for ch in path:
        if escaped:
            current.append(ch)
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch == ".":
            segments.append("".join(current))
            current = []
        else:
            current.append(ch)
    if escaped:
        current.append("\\")
    segments.append("".join(current))
    return segments


def format_path(path: JsonPath | None) -> str:
    if path is None:
        return "<root>"
    return path if isinstance(path, str) else repr(list(path))


def _is_list(value: Any) -> bool:
    return isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray))


def resolve_path(data: Any, path: JsonPath, *, label: str = "JSON path") -> Any:
    """Return the value at ``path`` or raise ``AssertionError`` naming the failing segment."""
    shown = format_path(path)
    current = data
    for segment in split_path(path):
        if isinstance(current, Mapping):
            key = str(segment)
            if key not in current:
                raise AssertionError(
                    f"{label} {shown!r} missing key {key!r}; available={sorted(current.keys())}."
                )
            current = current[key]
        elif _is_list(current):
            try:
                idx = int(segment)
            except ValueError as exc:
                raise AssertionError(
                    f"{label} {shown!r} expected integer index, got {segment!r}."
                ) from exc
            try:
                current = current[idx]
            except IndexError as exc:
                raise AssertionError(
                    f"{label} {shown!r} index {idx} out of range (len={len(current)})."
                ) from exc
        else:
            type_name = type(current).__name__
            raise AssertionError(f"{label} {shown!r} cannot traverse {segment!r} on {type_name}.")
    return current


def is_json_subset(expected: Any, actual: Any) -> bool:
    """True when every key/item of ``expected`` appears (recursively) in ``actual``.

    Mappings match by subset of keys; lists match element-wise with equal length.
    """
    if isinstance(expected, Mapping):
        return isinstance(actual, Mapping) and all(
            key in actual and is_json_subset(value, actual[key]) for key, value in expected.items()
        )
    if _is_list(expected):
        return (
            _is_list(actual)
            and len(actual) == len(expected)
            and all(is_json_subset(e, a) for e, a in zip(expected, actual, strict=True))
        )
    return expected == actual


def contains_fragment(fragment: Mapping[str, Any], data: Any) -> bool:
    """True when some object anywhere in ``data`` contains ``fragment`` as a subset."""
    if isinstance(data, Mapping):
        if is_json_subset(fragment, data):
            return True
        return any(contains_fragment(fragment, v) for v in data.values())
    if _is_list(data):
        return any(contains_fragment(fragment, v) for v in data)
    return False
