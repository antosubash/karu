"""Read ``name[]``, ``name[0]`` and ``name[key]`` in form and query keys as lists and objects.

This is what Inertia's client and HTML forms send for arrays and nested data.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from typing import Any

from karu._internal.errors import BadRequestError

__all__ = ["MAX_DEPTH", "MAX_KEYS", "as_index", "dotted_paths", "nest_pairs", "split_key"]

MAX_DEPTH = 10
"""How many names a key may have, such as three in ``items[0][name]``."""
MAX_KEYS = 1000
"""How many keys with brackets one query string or form may have."""

_KEY_RE = re.compile(r"([^\[\]]+)((?:\[[^\[\]]*\])+)")
# Longer numbers are ordinary keys: int() refuses very long ones, and no list is that long.
_INDEX_RE = re.compile(r"0|[1-9][0-9]{0,8}")


class _Leaf:
    __slots__ = ("is_list", "values")

    def __init__(self) -> None:
        self.values: list[Any] = []
        self.is_list = False


type _Branch = dict[str, _Branch | _Leaf]


def split_key(key: str) -> list[str]:
    """Return the names in a key: ``a[0][b]`` is ``["a", "0", "b"]``, and ``a[]`` is ``["a", ""]``.

    A key that isn't of this form is one name as it is.
    """
    if "[" not in key or (match := _KEY_RE.fullmatch(key)) is None:
        return [key]
    return [match[1], *match[2][1:-1].split("][")]


def as_index(name: str) -> int | None:
    """Return the number that a name stands for in a list, if it is one."""
    return int(name) if _INDEX_RE.fullmatch(name) else None


def dotted_paths(keys: Iterable[str]) -> list[str]:
    """Return each key as the dotted path that input transforms get for JSON: ``a.0.b``."""
    counts: dict[str, int] = {}
    paths: list[str] = []
    for key in keys:
        names = split_key(key)
        if len(names) > 1 and not names[-1]:
            prefix = ".".join(names[:-1])
            index = counts.get(prefix, 0)
            counts[prefix] = index + 1
            names[-1] = str(index)
        paths.append(".".join(names))
    return paths


def _refuse(message: str, **values: Any) -> BadRequestError:
    return BadRequestError(message, values=values)


def _add(tree: _Branch, key: str, value: Any, max_depth: int) -> None:
    if key.count("[") > max_depth:  # before anything is made of it
        raise _refuse("An input key is nested more than {max} levels deep.", max=max_depth)
    names = split_key(key)
    is_list = len(names) > 1 and not names[-1]
    if is_list:
        names = names[:-1]
    if len(names) > max_depth:
        raise _refuse("An input key is nested more than {max} levels deep.", max=max_depth)
    if "" in names[1:]:
        raise _refuse("Number the items of a list of objects or lists, as in items[0][name].")

    node = tree
    for name in names[:-1]:
        child = node.setdefault(name, {})
        if isinstance(child, _Leaf):
            raise _refuse("The input key '{key}' is used both as a value and a group.", key=key)
        node = child
    leaf = node.setdefault(names[-1], _Leaf())
    if not isinstance(leaf, _Leaf):
        raise _refuse("The input key '{key}' is used both as a value and a group.", key=key)
    leaf.values.append(value)
    leaf.is_list |= is_list


def _is_list(node: _Branch) -> bool:
    """Numbered from 0 without a gap is a list. Other numbers are the keys of a mapping."""
    return {as_index(name) for name in node} == set(range(len(node)))


def _empty(node: _Branch | _Leaf) -> Any:
    """Return what a row with nothing left stands as, or ``None`` if it isn't a row."""
    if isinstance(node, _Leaf):
        return [] if node.is_list else None
    return [] if _is_list(node) else {}


def _finish(node: _Branch | _Leaf, skip: Callable[[Any], bool] | None) -> tuple[bool, Any]:
    """Return whether anything is left of a node, and what it is."""
    if isinstance(node, _Leaf):
        values = [value for value in node.values if skip is None or not skip(value)]
        if not values:
            return False, None
        return True, values[0] if len(values) == 1 and not node.is_list else values

    is_list = _is_list(node)
    names = sorted(node, key=int) if is_list else list(node)
    done = [(name, *_finish(node[name], skip)) for name in names]
    if not any(present for _, present, _ in done):
        return False, None
    if not is_list:
        return True, {name: value for name, present, value in done if present}
    # An emptied row stays when others follow it, so that they don't move up.
    while not done[-1][1]:
        done.pop()
    rows = (value if present else _empty(node[name]) for name, present, value in done)
    return True, [row for row in rows if row is not None]


def nest_pairs(
    pairs: Sequence[tuple[str, Any]],
    *,
    skip: Callable[[Any], bool] | None = None,
    max_depth: int = MAX_DEPTH,
    max_keys: int = MAX_KEYS,
    uncounted: type | None = None,
) -> dict[str, Any]:
    """Collapse ``(key, value)`` pairs into one dict, following the brackets in the keys.

    A repeated key, or one that ends in ``[]``, gives a list. ``skip`` leaves a value out
    without moving the rows after it. Keys that contradict each other are a 400. ``max_keys``
    leaves out values of the ``uncounted`` type, which have a limit of their own.
    """
    counted = (key for key, value in pairs if uncounted is None or not isinstance(value, uncounted))
    if sum("[" in key for key in counted) > max_keys:
        raise _refuse("The input has more than {max} keys with brackets.", max=max_keys)
    tree: _Branch = {}
    for key, value in pairs:
        _add(tree, key, value, max_depth)
    out: dict[str, Any] = {}
    for name, node in tree.items():
        present, value = _finish(node, skip)
        if present:
            out[name] = value
    return out
