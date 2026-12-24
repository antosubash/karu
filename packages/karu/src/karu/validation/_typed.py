"""Follow dotted field paths through a declared type and the submitted data side by side."""

from __future__ import annotations

import dataclasses
from collections.abc import Collection, Iterator, Mapping, Sequence
from functools import lru_cache
from typing import Any, Literal, get_args, get_origin

from pydantic import MISSING, RootModel, TypeAdapter
from pydantic import ValidationError as PydanticValidationError
from pydantic_core import to_json

from karu._internal.annotations import (
    InputKeys,
    config_of,
    config_owner,
    declared_fields,
    field_infos,
    field_input_keys,
    union_choices,
    unwrap,
)

__all__ = [
    "UNRESOLVED",
    "FieldTarget",
    "adapter_for",
    "locate",
    "locate_one",
    "parse_as",
    "read_validated",
    "strip_union_labels",
]

UNRESOLVED: Any = object()
_EVERY: Any = object()  # what ``*`` in a pattern becomes


@dataclasses.dataclass(frozen=True, slots=True)
class _Item:
    annotation: Any
    value: Any
    depth: int
    """How many of the field's names lead to the item."""
    outer: Any
    """The type whose Pydantic config the item takes, if it has none itself."""

    def parsed(self) -> Any:
        return parse_as(self.annotation, self.value, self.outer)


@dataclasses.dataclass(frozen=True, slots=True)
class FieldTarget:
    """One field that a rule applies to."""

    path: str
    """Dotted path of the submitted key, so aliases appear as the client sent them."""
    names: tuple[str, ...]
    """The same path in the model's own field names."""
    annotation: Any
    """The declared type, or ``UNRESOLVED``."""
    value: Any
    """The submitted value, or ``UNRESOLVED`` when the client left it out."""
    item: _Item | None = None
    """The innermost list or mapping item that holds the field, when there is one."""
    outer: Any = None
    """The type whose Pydantic config the field takes."""

    def parse(self, value: Any) -> Any:
        """Return a value parsed as the field's declared type, else ``UNRESOLVED``."""
        return parse_as(self.annotation, value, self.outer)

    def final_value(self, validated: Any, parsed_items: dict[tuple[str, ...], Any]) -> Any:
        """Return the value the handler receives, else ``UNRESOLVED``.

        A validator may sort or filter a list, so an item is parsed again rather than looked up
        by its position in the validated model. ``parsed_items`` keeps each one for the next rule.
        """
        if self.item is None:
            out = read_validated(validated, self.names)
        else:
            key = self.names[: self.item.depth]
            if key not in parsed_items:
                parsed_items[key] = self.item.parsed()
            out = read_validated(parsed_items[key], self.names[self.item.depth :])
        if out is UNRESOLVED and self.value is not UNRESOLVED:
            return self.parse(self.value)
        return out


def _find_field(owner: Any, segment: str, outer: Any) -> str | None:
    """Return the name of the field that ``segment`` refers to by name or alias."""
    fields = declared_fields(owner)
    if segment in fields:
        return segment
    names = (name for name in fields if (segment,) in field_input_keys(owner, name, outer))
    return next(names, None)


def _item_type(tp: Any, segment: str) -> Any:
    """Return the declared type of one item in a list, tuple, set or mapping type."""
    origin, args = get_origin(tp), get_args(tp)
    if not isinstance(origin, type) or not args:
        return UNRESOLVED
    if issubclass(origin, Mapping):
        return args[1] if len(args) == 2 else UNRESOLVED
    if not issubclass(origin, Collection) or not segment.isdecimal():
        return UNRESOLVED
    if origin is tuple and args[-1] is not Ellipsis:
        return args[int(segment)] if int(segment) < len(args) else UNRESOLVED
    return args[0]


def _is_list(node: Any) -> bool:
    return isinstance(node, Sequence) and not isinstance(node, (str, bytes, bytearray))


def _read(node: Any, keys: InputKeys) -> Any:
    for key in keys:
        if isinstance(node, Mapping) and key in node:
            node = node[key]
        elif _is_list(node) and str(key).isdecimal() and int(key) < len(node):
            node = node[int(key)]
        else:
            return UNRESOLVED
    return node


def _branch_of(tp: Any, node: Any, outer: Any) -> Any:
    """Return the member of a union that Pydantic picks for a value, else the union itself."""
    parsed = parse_as(tp, node, outer)
    if parsed is not UNRESOLVED:
        for choice in union_choices(unwrap(tp)):
            candidate = parse_as(choice, node, outer)
            if type(candidate) is type(parsed) and candidate == parsed:
                return _structure(choice)
    return tp


def _structure(tp: Any) -> Any:
    """Return the type whose fields or items a dotted path goes into."""
    tp = unwrap(tp)
    while isinstance(tp, type) and issubclass(tp, RootModel):
        tp = unwrap(field_infos(tp)["root"].annotation)
    return tp


def locate(
    cls: Any,
    data: Any,
    pattern: str | Sequence[str],
    branches: dict[tuple[str, ...], Any] | None = None,
) -> Iterator[FieldTarget]:
    """Yield each field that ``pattern`` names, with ``*`` standing for every item.

    A sequence of names is taken literally, also where a client's key contains ``.`` or ``*``.

    A field the client left out is still yielded, with ``UNRESOLVED`` as its value, so that
    rules such as ``RequiredIf`` can report it. ``branches`` remembers which member of a union
    each value belongs to, for the next call with the same data.
    """
    branches = {} if branches is None else branches

    def _walk(
        node: Any,
        tp: Any,
        segments: list[Any],
        path: InputKeys,
        names: tuple[str, ...],
        item: _Item | None,
        outer: Any,
    ) -> Iterator[FieldTarget]:
        if not segments:
            yield FieldTarget(".".join(map(str, path)), names, tp, node, item, outer)
            return
        declared, tp = tp, _structure(tp)
        if union_choices(tp) and node is not UNRESOLVED:
            if names not in branches:
                union = declared if tp is unwrap(declared) else tp
                branches[names] = _branch_of(union, node, outer)
            tp = branches[names]
        outer = config_owner(tp, outer)
        segment, rest = segments[0], segments[1:]
        if segment is _EVERY:
            items = (
                node.items()
                if isinstance(node, Mapping)
                else enumerate(node)
                if _is_list(node)
                else ()
            )
            for key, value in items:
                step = str(key)
                child_type = _item_type(tp, step)
                inside = _Item(child_type, value, len(names) + 1, outer)
                yield from _walk(
                    value, child_type, rest, (*path, step), (*names, step), inside, outer
                )
            return
        is_index = _is_list(node) and segment.isdecimal()
        if item and node is not UNRESOLVED and not is_index and not isinstance(node, Mapping):
            return  # an item of another shape, which Pydantic has already judged
        name = _find_field(tp, segment, outer)
        if name is None and _EVERY not in rest:  # perhaps an alias that contains dots
            name = _find_field(tp, ".".join(segments), outer)
            rest = rest if name is None else []
        if name is None:
            name, child, candidates = segment, _item_type(tp, segment), [(segment,)]
        else:
            child, candidates = declared_fields(tp)[name], field_input_keys(tp, name, outer)
        for keys in candidates:
            if (value := _read(node, keys)) is not UNRESOLVED:
                break
        else:
            keys, value = candidates[0], UNRESOLVED
        if is_index:
            item = _Item(child, value, len(names) + 1, outer)
        yield from _walk(value, child, rest, (*path, *keys), (*names, name), item, outer)

    if isinstance(pattern, str):
        pattern = [_EVERY if part == "*" else part for part in pattern.split(".")]
    return _walk(data, cls, list(pattern), (), (), None, None)


def locate_one(
    cls: Any,
    data: Any,
    path: str | Sequence[str],
    branches: dict[tuple[str, ...], Any] | None = None,
) -> FieldTarget:
    """Return the single field at a path without ``*``; it is absent when its parent is."""
    names = tuple(path.split(".") if isinstance(path, str) else path)
    absent = FieldTarget(".".join(names), names, UNRESOLVED, UNRESOLVED)
    return next(locate(cls, data, path, branches), absent)


def read_validated(validated: Any, names: Sequence[str]) -> Any:
    """Read a field from the validated model by its field names, else ``UNRESOLVED``."""
    node = validated
    for name in names:
        while isinstance(node, RootModel):
            node = node.root
        if isinstance(node, Mapping) or _is_list(node):
            node = _read(node, (name,))
        else:
            node = getattr(node, name, UNRESOLVED)
        if node is UNRESOLVED or node is MISSING:
            return UNRESOLVED
    return node


@lru_cache(maxsize=512)
def _cached_adapter(tp: Any) -> TypeAdapter[Any]:
    return TypeAdapter(tp)


@lru_cache(maxsize=512)
def _list_adapter(tp: Any, outer: Any) -> TypeAdapter[Any]:
    # Pydantic takes no config beside a model, dataclass or TypedDict itself, only around one.
    return TypeAdapter(list[tp], config=config_of(outer))


def adapter_for(tp: Any) -> TypeAdapter[Any]:
    """Return the type's adapter, which takes Pydantic long to build for some types."""
    try:
        return _cached_adapter(tp)
    except TypeError:  # unhashable annotation metadata
        return TypeAdapter(tp)


def parse_as(annotation: Any, value: Any, outer: Any = None) -> Any:
    """Validate value against a declared type; return UNRESOLVED if impossible or invalid.

    ``outer`` is the type whose Pydantic config applies, as ``config_owner`` returns it.
    """
    if annotation is UNRESOLVED:
        return UNRESOLVED
    try:
        adapter = _list_adapter(annotation, outer)
    except Exception:
        try:  # unhashable annotation metadata, or a config that this type refuses
            adapter = TypeAdapter(list[annotation])
        except Exception:
            return UNRESOLVED
    try:
        return adapter.validate_python([value])[0]
    except (PydanticValidationError, TypeError, ValueError):
        pass
    try:  # a strict type takes a date or UUID as a string, but only from JSON
        return adapter.validate_json(to_json([value], inf_nan_mode="constants"))[0]
    except (PydanticValidationError, TypeError, ValueError):
        return UNRESOLVED


def _choose_branch(choices: list[Any], label: str) -> Any:
    """Return the union member that Pydantic's error label names, else UNRESOLVED."""
    for choice in choices:
        tp = _structure(choice)
        if getattr(tp, "__name__", None) == label:
            return tp
        tags = (unwrap(field) for field in declared_fields(tp).values())
        if any(get_origin(tag) is Literal and label in map(str, get_args(tag)) for tag in tags):
            return tp
    return UNRESOLVED


def strip_union_labels(cls: Any, loc: Sequence[int | str]) -> list[str]:
    """Drop the union member names that Pydantic adds to an error's location.

    ``v: int | UUID`` reports ``("v", "int")`` and ``("v", "uuid")``, but the form has only ``v``.
    """
    tp, outer, out = cls, None, []
    for segment in loc:
        tp = _structure(tp)
        choices = union_choices(tp)
        if choices and isinstance(segment, str):
            tp = _choose_branch(choices, segment)
            continue
        out.append(str(segment))
        outer = config_owner(tp, outer)
        name = _find_field(tp, str(segment), outer)
        tp = _item_type(tp, str(segment)) if name is None else declared_fields(tp)[name]
    return out
