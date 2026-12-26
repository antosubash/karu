"""Segment tries for O(depth) route conflict detection and dynamic route matching."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from karu._internal.routepattern import Segment

if TYPE_CHECKING:
    from karu.routing.matcher import CompiledRoute

__all__ = ["ConflictTrie", "MatchTrie"]


class _ConflictNode:
    __slots__ = ("leaves", "param", "static")

    def __init__(self) -> None:
        self.static: dict[str, _ConflictNode] = {}
        self.param: _ConflictNode | None = None
        self.leaves: list[int] = []


class ConflictTrie:
    """Index compiled route variants by (domain, is_wildcard, length) for conflict lookup."""

    __slots__ = ("_roots",)

    def __init__(self) -> None:
        self._roots: dict[tuple[str, bool, int], _ConflictNode] = {}

    def candidates(self, domain: str, variants: Sequence[tuple[Segment, ...]]) -> set[int]:
        """Return indices of previously inserted routes that could conflict with any variant."""
        found: set[int] = set()
        for variant in variants:
            is_wild = bool(variant and variant[-1].kind == "wildcard")
            root = self._roots.get((domain, is_wild, len(variant)))
            if root is None:
                continue
            prefix = variant[:-1] if is_wild else variant
            self._collect(root, prefix, 0, found)
        return found

    def insert(
        self, domain: str, variants: Sequence[tuple[Segment, ...]], route_index: int
    ) -> None:
        """Insert a route's variants into the conflict index."""
        for variant in variants:
            is_wild = bool(variant and variant[-1].kind == "wildcard")
            key = (domain, is_wild, len(variant))
            node = self._roots.get(key)
            if node is None:
                node = _ConflictNode()
                self._roots[key] = node
            prefix = variant[:-1] if is_wild else variant
            for seg in prefix:
                if seg.kind == "static":
                    nxt = node.static.get(seg.value)
                    if nxt is None:
                        nxt = _ConflictNode()
                        node.static[seg.value] = nxt
                    node = nxt
                else:
                    if node.param is None:
                        node.param = _ConflictNode()
                    node = node.param
            node.leaves.append(route_index)

    @classmethod
    def _collect(
        cls,
        node: _ConflictNode,
        prefix: tuple[Segment, ...],
        depth: int,
        out: set[int],
    ) -> None:
        if depth == len(prefix):
            out.update(node.leaves)
            return
        seg = prefix[depth]
        next_depth = depth + 1
        if seg.kind == "static":
            child = node.static.get(seg.value)
            if child is not None:
                cls._collect(child, prefix, next_depth, out)
            if node.param is not None:
                cls._collect(node.param, prefix, next_depth, out)
        else:
            for child in node.static.values():
                cls._collect(child, prefix, next_depth, out)
            if node.param is not None:
                cls._collect(node.param, prefix, next_depth, out)


type _Entry = tuple[int, CompiledRoute, tuple[str, ...]]


class _MatchNode:
    __slots__ = ("leaves", "param", "static", "wildcards")

    def __init__(self) -> None:
        self.static: dict[str, _MatchNode] = {}
        self.param: _MatchNode | None = None
        self.leaves: list[_Entry] = []
        self.wildcards: list[_Entry] = []


class MatchTrie:
    """Segment trie for O(depth) dynamic/domain route lookup preserving specificity order."""

    __slots__ = ("_empty", "_root")

    def __init__(self, entries: Sequence[_Entry]) -> None:
        self._root = _MatchNode()
        self._empty = not entries
        for entry in entries:
            _, route, _ = entry
            for variant in route.variants:
                node = self._root
                is_wild = bool(variant and variant[-1].kind == "wildcard")
                prefix = variant[:-1] if is_wild else variant
                for seg in prefix:
                    if seg.kind == "static":
                        nxt = node.static.get(seg.value)
                        if nxt is None:
                            nxt = _MatchNode()
                            node.static[seg.value] = nxt
                        node = nxt
                    else:
                        if node.param is None:
                            node.param = _MatchNode()
                        node = node.param
                if is_wild:
                    node.wildcards.append(entry)
                else:
                    node.leaves.append(entry)

    def candidates(self, path_parts: tuple[str, ...]) -> list[_Entry]:
        """Return candidate routes for ``path_parts`` in precomputed specificity order."""
        if self._empty:
            return []
        found: list[_Entry] = []
        self._walk(self._root, path_parts, 0, len(path_parts), found)
        if len(found) <= 1:
            return found
        found.sort(key=lambda item: item[0])
        deduped: list[_Entry] = []
        last_idx = -1
        for item in found:
            if item[0] != last_idx:
                deduped.append(item)
                last_idx = item[0]
        return deduped

    @classmethod
    def _walk(
        cls,
        node: _MatchNode,
        parts: tuple[str, ...],
        depth: int,
        length: int,
        out: list[_Entry],
    ) -> None:
        if node.wildcards:
            out.extend(node.wildcards)
        if depth == length:
            if node.leaves:
                out.extend(node.leaves)
            return
        part = parts[depth]
        next_depth = depth + 1
        static_child = node.static.get(part)
        if static_child is not None:
            cls._walk(static_child, parts, next_depth, length, out)
        if node.param is not None:
            cls._walk(node.param, parts, next_depth, length, out)
