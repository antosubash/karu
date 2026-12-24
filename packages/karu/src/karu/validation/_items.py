"""Find what a rule on list items has to check: the items that the handler receives."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Hashable, Iterator, Sequence
from dataclasses import replace
from typing import Any

from karu._internal.hashable import hashable_key
from karu.validation._typed import (
    UNRESOLVED,
    Dumped,
    FieldTarget,
    as_plain,
    locate,
    locate_one,
    read_validated,
)
from karu.validation.rule import ValidationContext

__all__ = ["ReceivedItems"]


def _content(value: Any) -> Hashable:
    """Return a key for what an item was given, without defaults, which may differ each time."""
    return hashable_key(as_plain(value, only_set=True))


class ReceivedItems:
    """The items in a validated model, each with the item that the client sent for it.

    A validator may sort, filter or change a list, or build it from other input. An item that
    the client sent is checked as it was sent. Any other one is checked as the handler gets it,
    and its errors are about the list, because the client doesn't know the item by an index.
    """

    def __init__(self, sent: ValidationContext) -> None:
        self._sent = sent
        dumped = Dumped(as_plain(sent.validated))
        self._received = replace(sent, submitted=dumped, branches={})
        self._matches: dict[str, dict[tuple[str, ...], FieldTarget]] = {}

    def _locate(self, ctx: ValidationContext, pattern: str) -> Iterator[FieldTarget]:
        return locate(ctx.model, ctx.submitted, pattern, ctx.branches)

    def _final(self, target: FieldTarget) -> Any:
        return target.final_value(self._sent.validated, self._sent.parsed_items)

    def _match(self, pattern: str) -> dict[tuple[str, ...], FieldTarget]:
        """Return the sent item for each received one that has the same content."""
        sent: dict[Hashable, deque[FieldTarget]] = defaultdict(deque)
        for target in self._locate(self._sent, pattern):
            if (item := self._final(target)) is not UNRESOLVED:
                sent[_content(item)].append(target)
        matches: dict[tuple[str, ...], FieldTarget] = {}
        for target in self._locate(self._received, pattern):
            item = read_validated(self._sent.validated, target.names)
            same = sent.get(_content(target.value if item is UNRESOLVED else item))
            if same:
                matches[target.names] = same.popleft()
        return matches

    def _list_path(self, names: Sequence[str]) -> str:
        ctx = self._sent
        return locate_one(ctx.model, ctx.submitted, names, ctx.branches).path

    def targets(self, pattern: str) -> Iterator[tuple[ValidationContext, FieldTarget]]:
        """Yield each field that ``pattern`` names, with the context to check it in."""
        segments = pattern.split(".")
        first = segments.index("*")
        last = len(segments) - 1 - segments[::-1].index("*")
        items = ".".join(segments[: first + 1])
        if items not in self._matches:
            self._matches[items] = self._match(items)
        sent = {target.names: target for target in self._locate(self._sent, pattern)}
        for target in self._locate(self._received, pattern):
            item = self._matches[items].get(target.names[: first + 1])
            if item is None:
                path = self._list_path(target.names[:first])
                yield self._received, replace(target, path=path)
                continue
            inside = target.names[first + 1 :]
            own = sent.get((*item.names, *inside))
            if own is None:  # the client sent the item in another form
                yield self._received, replace(target, path=".".join((item.path, *inside)))
            elif own.value is UNRESOLVED or self._is_same(own, target):
                yield self._sent, own
            else:  # a list inside the item was sorted or filtered
                path = self._list_path((*item.names, *inside)[:last])
                yield self._received, replace(target, path=path)

    def _is_same(self, own: FieldTarget, received: FieldTarget) -> bool:
        value = read_validated(self._sent.validated, received.names)
        value = received.value if value is UNRESOLVED else value
        return _content(self._final(own)) == _content(value)
