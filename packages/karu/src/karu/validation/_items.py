"""Find what a rule on list items has to check: the items that the handler receives."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Hashable, Iterator, Mapping, Sequence, Set
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import Annotated, Any, get_args, get_origin

from pydantic import RootModel

from karu._internal.annotations import (
    adapter_for,
    expand_alias,
    field_infos,
    input_keys,
    type_key,
    union_choices,
    unwrap,
)
from karu._internal.hashable import hashable_key
from karu.i18n._translate import tr
from karu.validation._typed import (
    UNRESOLVED,
    FieldTarget,
    Source,
    as_plain,
    locate,
    locate_one,
    plain_fields,
    read_validated,
)
from karu.validation.rule import ValidationContext

__all__ = ["MAX_ITEMS", "ReceivedItems", "may_change_input", "too_many_items"]

MAX_ITEMS = 1000
"""How many items a rule checks, unless each list on its path declares a ``max_length``."""

type Names = tuple[str, ...]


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


def _has_items(value: Any) -> bool:
    """Return True for a value whose items ``*`` stands for."""
    while isinstance(value, RootModel):
        value = value.root
    if isinstance(value, (str, bytes, bytearray)):
        return False
    return isinstance(value, (Mapping, Sequence, Set))


def _is_inside(names: Names, lists: set[Names]) -> bool:
    return any(names[:length] in lists for length in range(len(names)))


def _runs_code(schema: Any) -> bool:
    """Return True if a Pydantic core schema calls a function that may change what it returns."""
    if isinstance(schema, (list, tuple)):
        return any(map(_runs_code, schema))
    if not isinstance(schema, dict):
        return False
    kind = schema.get("type")
    if not isinstance(kind, str):  # a mapping of fields, not a schema
        return any(map(_runs_code, schema.values()))
    if kind.startswith("function-") or kind == "call":
        return True
    if any(schema.get(key) for key in ("post_init", "custom_init", "default_factory_takes_data")):
        return True
    skipped = ("metadata", "serialization", "default")
    return any(_runs_code(value) for key, value in schema.items() if key not in skipped)


@lru_cache(maxsize=512)
def _may_change_input(tp: Any, _key: Hashable) -> bool:
    return _runs_code(adapter_for(tp).core_schema)


def may_change_input(tp: Any) -> bool:
    """Return True if the type has validators, so its lists may differ from those sent."""
    try:
        return _may_change_input(tp, type_key(tp))
    except TypeError:  # unhashable annotation metadata
        return True


@dataclass(frozen=True, slots=True)
class _Match:
    sent: FieldTarget
    is_same: bool
    """False when only the fields that the client sent are the same."""


def _declared_max(tp: Any) -> int | None:
    """Return the ``max_length`` that Pydantic enforces for a list."""
    tp = expand_alias(tp)
    if get_origin(tp) is Annotated:
        inner, *markers = get_args(tp)
        nested = (item for marker in markers for item in getattr(marker, "metadata", ()))
        found = (getattr(marker, "max_length", None) for marker in (*markers, *nested))
        return next((limit for limit in found if limit is not None), _declared_max(inner))
    choices = union_choices(tp)
    return _declared_max(choices[0]) if len(choices) == 1 else None


def too_many_items(
    ctx: ValidationContext, pattern: str, received: ReceivedItems | None
) -> tuple[str, str] | None:
    """Return a path and an error if ``pattern`` names more items than a rule may check.

    Rules run in Python for each item, so a small request could keep the server busy.
    """
    segments = pattern.split(".")
    for source in (ctx, received.context) if received else (ctx,):
        is_declared = True
        # A list is only looked into once it is known to have few enough items.
        for depth in (index for index, segment in enumerate(segments) if segment == "*"):
            names = ".".join(segments[:depth]) or ()
            lists = list(locate(ctx.model, source.submitted, names, source.branches))
            limits = [_declared_max(target.annotation) for target in lists]
            is_declared = is_declared and None not in limits
            allowed = max(MAX_ITEMS, sum(filter(None, limits))) if is_declared else MAX_ITEMS
            if sum(len(t.value) for t in lists if _has_items(t.value)) > allowed:
                outermost = segments[: segments.index("*")]
                target = locate_one(ctx.model, ctx.submitted, outermost, ctx.branches)
                path = target.path or "__root__"
                label = replace(ctx, field_path=path, target=target).label
                return path, tr(
                    "The {field} must not have more than {max} items.", field=label, max=allowed
                )
    return None


class ReceivedItems:
    """The items in a validated model, each with the item that the client sent for it.

    A validator may sort, filter or change a list, or build it from other input. An item that
    the client sent is checked as it was sent. Any other one is checked as the handler gets it,
    and its errors are about the list, unless it is plainly the one sent at the same index.
    """

    def __init__(self, sent: ValidationContext) -> None:
        self._sent = sent
        dumped = Source(plain_fields(sent.validated), by_name=True)
        self.context = replace(sent, submitted=dumped, branches={})
        self._matches: dict[str, dict[tuple[str, ...], _Match]] = {}

    def _locate(self, ctx: ValidationContext, pattern: str | Names) -> Iterator[FieldTarget]:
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
        received = list(self._locate(self.context, pattern))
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

    def _replaced_lists(self, segments: list[str]) -> tuple[set[Names], set[Names]]:
        """Return the lists that a validator made into something else, such as joined text.

        The first set has their paths in the validated model, the second one in the input.
        """
        first = segments.index("*")
        matches = self._matches[".".join(segments[: first + 1])]
        received: set[Names] = set()
        sent: set[Names] = set()
        for depth in [index for index, segment in enumerate(segments) if segment == "*"]:
            path = ".".join(segments[:depth]) or ()
            given = {t.names for t in self._locate(self._sent, path) if _has_items(t.value)}
            for target in self._locate(self.context, path):
                match = matches.get(target.names[: first + 1])
                names = (*match.sent.names, *target.names[first + 1 :]) if match else target.names
                value = self._value(target)
                if names in given and value is not None and not _has_items(value):
                    received.add(target.names)
                    sent.add(names)
        return received, sent

    def targets(self, pattern: str) -> Iterator[tuple[ValidationContext, FieldTarget]]:
        """Yield each field that ``pattern`` names, with the context to check it in."""
        segments = pattern.split(".")
        first = segments.index("*")
        last = len(segments) - 1 - segments[::-1].index("*")
        items = ".".join(segments[: first + 1])
        if items not in self._matches:
            self._matches[items] = self._match(items)
        sent = {target.names: target for target in self._locate(self._sent, pattern)}
        replaced, unread = self._replaced_lists(segments)
        for target in sent.values() if unread else ():  # there is only the input to check
            if _is_inside(target.names, unread):
                yield self._sent, target
        for target in self._locate(self.context, pattern):
            if replaced and _is_inside(target.names, replaced):
                continue
            match = self._matches[items].get(target.names[: first + 1])
            if match is None:
                path = self._list_path(target.names[:first])
                yield self.context, replace(target, path=path)
                continue
            inside = target.names[first + 1 :]
            own = sent.get((*match.sent.names, *inside))
            path = own.path if own else ".".join((match.sent.path, *inside))
            if own is None or not match.is_same:  # sent in another form, or changed since
                yield self.context, replace(target, path=path)
            elif own.value is UNRESOLVED or (
                _content(self._final(own)) == _content(self._value(target))
            ):
                yield self._sent, own
            else:  # a list inside the item was sorted or filtered
                path = self._list_path((*match.sent.names, *inside)[:last])
                yield self.context, replace(target, path=path)
