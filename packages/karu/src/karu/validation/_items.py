"""Find what a rule on list items has to check: the items that the handler receives."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Hashable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from karu._internal.annotations import field_infos, input_keys, unwrap
from karu._internal.hashable import hashable_key
from karu.validation._typed import (
    UNRESOLVED,
    FieldTarget,
    Source,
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


def _known_keys(item: FieldTarget) -> set[Any]:
    """Return the top-level keys that the item's type reads a field from."""
    tp = unwrap(item.annotation)
    infos = field_infos(tp, item.outer)
    return {keys[0] for name in infos for keys in input_keys(tp, name, infos[name], item.outer)}


def _kept_fields(sent: FieldTarget, parsed: Any, received: Any) -> list[bool]:
    """Return for each field that the client sent whether ``received`` still has its value."""
    fields = field_infos(type(parsed))
    if not isinstance(sent.value, Mapping) or type(parsed) is not type(received):
        return []
    source = Source(sent.value, from_json=sent.from_json)
    given = [n for n in fields if locate_one(type(parsed), source, (n,)).value is not UNRESOLVED]
    return [_content(getattr(parsed, name)) == _content(getattr(received, name)) for name in given]


@dataclass(frozen=True, slots=True)
class _Match:
    sent: FieldTarget
    is_same: bool
    """False when only the fields that the client sent are the same."""


class ReceivedItems:
    """The items in a validated model, each with the item that the client sent for it.

    A validator may sort, filter or change a list, or build it from other input. An item that
    the client sent is checked as it was sent. Any other one is checked as the handler gets it,
    and its errors are about the list, unless it is plainly the one sent at the same index.
    """

    def __init__(self, sent: ValidationContext) -> None:
        self._sent = sent
        dumped = Source(as_plain(sent.validated), by_name=True)
        self._received = replace(sent, submitted=dumped, branches={})
        self._matches: dict[str, dict[tuple[str, ...], _Match]] = {}

    def _locate(self, ctx: ValidationContext, pattern: str) -> Iterator[FieldTarget]:
        return locate(ctx.model, ctx.submitted, pattern, ctx.branches)

    def _final(self, target: FieldTarget) -> Any:
        return target.final_value(self._sent.validated, self._sent.parsed_items)

    def _match(self, pattern: str) -> dict[tuple[str, ...], _Match]:
        """Return the sent item for each received one."""
        parsed = {t.names: (t, self._final(t)) for t in self._locate(self._sent, pattern)}
        same: dict[Hashable, deque[FieldTarget]] = defaultdict(deque)
        for target, item in parsed.values():
            if item is not UNRESOLVED:
                same[_content(item)].append(target)
        matches: dict[tuple[str, ...], _Match] = {}
        received = list(self._locate(self._received, pattern))
        for target in received:
            item = self._value(target)
            if queue := same.get(_content(item)):
                matches[target.names] = _Match(queue.popleft(), is_same=True)
            elif target.names in parsed and (kept := _kept_fields(*parsed[target.names], item)):
                sent = parsed[target.names][0]
                if all(kept):
                    matches[target.names] = _Match(sent, is_same=False)
                if len(received) != len(parsed):  # so the same index may be another item
                    continue
                # Such as ``password_confirmation``, which only the input has.
                extra = sent.value.keys() - target.value.keys() - _known_keys(sent)
                target.value.update({key: sent.value[key] for key in extra})
        return matches

    def _value(self, received: FieldTarget) -> Any:
        value = read_validated(self._sent.validated, received.names)
        return received.value if value is UNRESOLVED else value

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
            match = self._matches[items].get(target.names[: first + 1])
            if match is None:
                path = self._list_path(target.names[:first])
                yield self._received, replace(target, path=path)
                continue
            inside = target.names[first + 1 :]
            own = sent.get((*match.sent.names, *inside))
            path = own.path if own else ".".join((match.sent.path, *inside))
            if own is None or not match.is_same:  # sent in another form, or changed since
                yield self._received, replace(target, path=path)
            elif own.value is UNRESOLVED or (
                _content(self._final(own)) == _content(self._value(target))
            ):
                yield self._sent, own
            else:  # a list inside the item was sorted or filtered
                path = self._list_path((*match.sent.names, *inside)[:last])
                yield self._received, replace(target, path=path)
