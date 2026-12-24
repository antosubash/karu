"""Follow dotted field paths through a declared type and the submitted data side by side."""

from __future__ import annotations

import dataclasses
import types
from collections.abc import Collection, Iterator, Mapping, Sequence
from functools import lru_cache
from typing import (
    Annotated,
    Any,
    Literal,
    TypeAliasType,
    Union,
    get_args,
    get_origin,
    get_type_hints,
    is_typeddict,
)

from pydantic import MISSING, AliasChoices, AliasPath, TypeAdapter
from pydantic import ValidationError as PydanticValidationError

__all__ = [
    "UNRESOLVED",
    "FieldTarget",
    "declared_fields",
    "field_input_keys",
    "iter_types",
    "locate",
    "locate_one",
    "parse_as",
    "read_validated",
    "strip_union_labels",
]

UNRESOLVED: Any = object()
_EVERY: Any = object()  # what ``*`` in a pattern becomes
type _Keys = tuple[str | int, ...]


@dataclasses.dataclass(frozen=True, slots=True)
class _Item:
    annotation: Any
    value: Any
    depth: int
    """How many of the field's names lead to the item."""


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

    def final_value(self, validated: Any) -> Any:
        """Return the value the handler receives, else ``UNRESOLVED``.

        A validator may sort or filter a list, so an item is parsed again rather than looked up
        by its position in the validated model.
        """
        if self.item is None:
            out = read_validated(validated, self.names)
        else:
            parsed = parse_as(self.item.annotation, self.item.value)
            out = read_validated(parsed, self.names[self.item.depth :])
        return parse_as(self.annotation, self.value) if out is UNRESOLVED else out


def _expand_alias(tp: Any) -> Any:
    """Return what a ``type X = ...`` alias stands for, or ``tp`` itself."""
    while True:
        if isinstance(tp, TypeAliasType):
            tp = tp.__value__
        elif isinstance(origin := get_origin(tp), TypeAliasType):
            tp = origin.__value__[get_args(tp)]
        else:
            return tp


def _union_choices(tp: Any) -> list[Any]:
    if get_origin(tp) not in (Union, types.UnionType):
        return []
    return [arg for arg in get_args(tp) if arg is not type(None) and arg is not MISSING]


def _unwrap(tp: Any) -> Any:
    """Strip aliases and Annotated / Optional / MISSING wrappers to the effective declared type."""
    while True:
        tp = _expand_alias(tp)
        if get_origin(tp) is Annotated:
            tp = get_args(tp)[0]
        elif len(choices := _union_choices(tp)) == 1:
            tp = choices[0]
        else:
            return tp


def iter_types(annotation: Any) -> Iterator[Any]:
    """Yield every type and ``Annotated`` marker that an annotation is made of."""
    pending, seen = [annotation], []
    while pending:
        tp = _expand_alias(pending.pop())
        if any(tp is known for known in seen):
            continue
        seen.append(tp)
        origin = get_origin(tp)
        if origin is None:
            yield tp
            continue
        if origin is not Annotated:
            yield origin
        if origin is not Literal:
            pending.extend(get_args(tp))


def _pydantic_fields(tp: Any) -> Mapping[str, Any]:
    fields = getattr(tp, "__pydantic_fields__", None) if isinstance(tp, type) else None
    return fields if isinstance(fields, Mapping) else {}


def declared_fields(tp: Any) -> dict[str, Any]:
    """Return the field annotations of a Pydantic model, dataclass or TypedDict, else ``{}``."""
    if fields := _pydantic_fields(tp):
        return {
            name: Annotated[(info.annotation, *info.metadata)] if info.metadata else info.annotation
            for name, info in fields.items()
        }
    if not isinstance(tp, type) or not (dataclasses.is_dataclass(tp) or is_typeddict(tp)):
        return {}
    try:
        return get_type_hints(tp, include_extras=True)
    except (NameError, TypeError):  # a forward reference that can't be resolved here
        return dict(getattr(tp, "__annotations__", {}))


def field_input_keys(owner: Any, name: str) -> list[_Keys]:
    """Return the input locations Pydantic reads a field from, in the order it tries them."""
    info = _pydantic_fields(owner).get(name)
    alias = getattr(info, "validation_alias", None)
    if alias is None:
        return [(name,)]
    config = getattr(owner, "model_config", None) or getattr(owner, "__pydantic_config__", {})
    keys: list[_Keys] = []
    if config.get("validate_by_alias") is not False:
        for choice in alias.choices if isinstance(alias, AliasChoices) else [alias]:
            keys.append(tuple(choice.path) if isinstance(choice, AliasPath) else (choice,))
    if not keys or config.get("validate_by_name") or config.get("populate_by_name"):
        keys.append((name,))
    return keys


def _find_field(owner: Any, segment: str) -> str | None:
    """Return the name of the field that ``segment`` refers to by name or alias."""
    fields = declared_fields(owner)
    if segment in fields:
        return segment
    return next((name for name in fields if (segment,) in field_input_keys(owner, name)), None)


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


def _read(node: Any, keys: _Keys) -> Any:
    for key in keys:
        if isinstance(node, Mapping) and key in node:
            node = node[key]
        elif _is_list(node) and str(key).isdecimal() and int(key) < len(node):
            node = node[int(key)]
        else:
            return UNRESOLVED
    return node


def locate(cls: Any, data: Any, pattern: str | Sequence[str]) -> Iterator[FieldTarget]:
    """Yield each field that ``pattern`` names, with ``*`` standing for every item.

    A sequence of names is taken literally, also where a client's key contains ``.`` or ``*``.

    A field the client left out is still yielded, with ``UNRESOLVED`` as its value, so that
    rules such as ``RequiredIf`` can report it.
    """

    def _walk(
        node: Any,
        tp: Any,
        segments: list[Any],
        path: _Keys,
        names: tuple[str, ...],
        item: _Item | None,
    ) -> Iterator[FieldTarget]:
        if not segments:
            yield FieldTarget(".".join(map(str, path)), names, tp, node, item)
            return
        tp = _unwrap(tp)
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
                inside = _Item(child_type, value, len(names) + 1)
                yield from _walk(value, child_type, rest, (*path, step), (*names, step), inside)
            return
        is_index = _is_list(node) and segment.isdecimal()
        if item and node is not UNRESOLVED and not is_index and not isinstance(node, Mapping):
            return  # an item of another shape, which Pydantic has already judged
        name = _find_field(tp, segment)
        if name is None and _EVERY not in rest and (name := _find_field(tp, ".".join(segments))):
            rest = []  # an alias that contains dots
        if name is None:
            name, child, candidates = segment, _item_type(tp, segment), [(segment,)]
        else:
            child, candidates = declared_fields(tp)[name], field_input_keys(tp, name)
        for keys in candidates:
            if (value := _read(node, keys)) is not UNRESOLVED:
                break
        else:
            keys, value = candidates[0], UNRESOLVED
        if is_index:
            item = _Item(child, value, len(names) + 1)
        yield from _walk(value, child, rest, (*path, *keys), (*names, name), item)

    if isinstance(pattern, str):
        pattern = [_EVERY if part == "*" else part for part in pattern.split(".")]
    return _walk(data, cls, list(pattern), (), (), None)


def locate_one(cls: Any, data: Any, path: str | Sequence[str]) -> FieldTarget:
    """Return the single field at a path without ``*``."""
    return next(locate(cls, data, path))


def read_validated(validated: Any, names: Sequence[str]) -> Any:
    """Read a field from the validated model by its field names, else ``UNRESOLVED``."""
    node = validated
    for name in names:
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


def parse_as(annotation: Any, value: Any) -> Any:
    """Validate value against a declared type; return UNRESOLVED if impossible or invalid."""
    if annotation is UNRESOLVED:
        return UNRESOLVED
    try:
        try:
            adapter = _cached_adapter(annotation)
        except TypeError:  # unhashable annotation metadata: build uncached
            adapter = TypeAdapter(annotation)
    except Exception:
        return UNRESOLVED
    try:
        return adapter.validate_python(value)
    except (PydanticValidationError, TypeError, ValueError):
        return UNRESOLVED


def _choose_branch(choices: list[Any], label: str) -> Any:
    """Return the union member that Pydantic's error label names, else UNRESOLVED."""
    for choice in choices:
        tp = _unwrap(choice)
        if getattr(tp, "__name__", None) == label:
            return tp
        tags = (_unwrap(field) for field in declared_fields(tp).values())
        if any(get_origin(tag) is Literal and label in map(str, get_args(tag)) for tag in tags):
            return tp
    return UNRESOLVED


def strip_union_labels(cls: Any, loc: Sequence[int | str]) -> list[str]:
    """Drop the union member names that Pydantic adds to an error's location.

    ``v: int | UUID`` reports ``("v", "int")`` and ``("v", "uuid")``, but the form has only ``v``.
    """
    tp, out = cls, []
    for segment in loc:
        tp = _unwrap(tp)
        choices = _union_choices(tp)
        if choices and isinstance(segment, str):
            tp = _choose_branch(choices, segment)
            continue
        out.append(str(segment))
        name = _find_field(tp, str(segment))
        tp = _item_type(tp, str(segment)) if name is None else declared_fields(tp)[name]
    return out
