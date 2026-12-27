"""Follow dotted field paths through a declared type and the submitted data side by side."""

from __future__ import annotations

import contextlib
import dataclasses
from collections.abc import Collection, Hashable, Iterator, Mapping, Sequence
from datetime import tzinfo
from enum import Enum
from functools import lru_cache, partial
from typing import Any, Literal, get_args, get_origin

from pydantic import MISSING, BaseModel, RootModel, Secret, SecretBytes, SecretStr, TypeAdapter
from pydantic.fields import FieldInfo
from pydantic_core import PydanticUndefined, to_json

from karu._internal.annotations import (
    InputKeys,
    adapter_for,
    annotation_of,
    config_of,
    config_owner,
    declared_fields,
    field_infos,
    input_keys,
    type_key,
    union_choices,
    unwrap,
)
from karu.validation._moments import read_moments

__all__ = [
    "UNRESOLVED",
    "FieldTarget",
    "Source",
    "as_plain",
    "field_values",
    "item_type",
    "locate",
    "locate_one",
    "parse_as",
    "plain_fields",
    "read_validated",
    "strip_union_labels",
    "structure",
]

UNRESOLVED: Any = object()
_EVERY: Any = object()  # what ``*`` in a pattern becomes


@dataclasses.dataclass(frozen=True, slots=True)
class Source:
    """Data to look for fields in, with how to read it."""

    data: Any
    from_json: bool = False
    """Whether Pydantic read it as JSON, which it does by other rules than Python objects."""
    by_name: bool = False
    """Whether ``as_plain`` made it, so that the keys are field names and never aliases."""
    zone: tzinfo | None = None
    """The zone of dates and times that name none, as Pydantic read them."""


def field_values(value: Any, *, only_set: bool = False) -> dict[str, Any]:
    """Return the fields and extra values of a model, dataclass or NamedTuple."""
    names = field_infos(type(value))
    found = dict(getattr(value, "__pydantic_extra__", None) or {})
    if only_set and isinstance(value, BaseModel):
        names = [name for name in names if name in value.model_fields_set]
    found |= {name: getattr(value, name, MISSING) for name in names}
    return {name: item for name, item in found.items() if item is not MISSING}


class PlainFields(Mapping[Any, Any]):
    """What ``as_plain`` returns for a model, with each field converted when it is first read.

    A long list that no rule looks at then costs nothing.
    """

    def __init__(self, value: Any) -> None:
        self._values = value if isinstance(value, Mapping) else field_values(value)
        self._plain: dict[Any, Any] = {}

    def __getitem__(self, key: Any) -> Any:
        if key not in self._plain:
            self._plain[key] = as_plain(self._values[key])
        return self._plain[key]

    def __contains__(self, key: object) -> bool:
        return key in self._values

    def __iter__(self) -> Iterator[Any]:
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)


def plain_fields(value: Any) -> Any:
    """Return ``PlainFields`` for a value that has fields or keys, else ``as_plain(value)``."""
    while isinstance(value, RootModel):
        value = value.root
    has_fields = isinstance(value, Mapping) or field_infos(type(value))
    return PlainFields(value) if has_fields else as_plain(value)


def as_plain(value: Any, *, only_set: bool = False) -> Any:
    """Return a validated value as input has it: no models, enum members or secret wrappers.

    Pydantic's own ``model_dump()`` would apply serializers, which say how to show a value.
    ``only_set`` leaves out the fields of Pydantic models that have their default.
    """
    if isinstance(value, RootModel):
        return as_plain(value.root, only_set=only_set)
    if isinstance(value, Mapping):
        return {key: as_plain(item, only_set=only_set) for key, item in value.items()}
    if field_infos(type(value)):
        fields = field_values(value, only_set=only_set)
        return {name: as_plain(item, only_set=only_set) for name, item in fields.items()}
    if _is_list(value) or isinstance(value, (set, frozenset)):
        return [as_plain(item, only_set=only_set) for item in value]
    if isinstance(value, Enum):
        return value.value
    is_secret = isinstance(value, (Secret, SecretStr, SecretBytes))
    return value.get_secret_value() if is_secret else value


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
    item: FieldTarget | None = None
    """The innermost list or mapping item that holds the field, when there is one."""
    outer: Any = None
    """The type whose Pydantic config the field takes."""
    info: FieldInfo | None = None
    """The field's declaration, when it is a field that the client could have sent."""
    from_json: bool = False
    zone: tzinfo | None = None

    def parse(self, value: Any) -> Any:
        """Return a value parsed as the field's declared type, else ``UNRESOLVED``."""
        if self.zone is not None and self.annotation is not UNRESOLVED:
            value, _ = read_moments(self.annotation, value, self.zone, strict=False)
        return parse_as(self.annotation, value, self.outer, from_json=self.from_json)

    def final_value(self, validated: Any, parsed_items: dict[tuple[str, ...], Any]) -> Any:
        """Return the value the handler receives, else ``UNRESOLVED``.

        A validator may sort or filter a list, so an item is parsed again rather than looked up
        by its position in the validated model. ``parsed_items`` keeps each one for the next rule.
        """
        if self.item is None:
            out = read_validated(validated, self.names)
        else:
            key = self.item.names
            if key not in parsed_items:
                parsed_items[key] = self.item.parse(self.item.value)
            out = read_validated(parsed_items[key], self.names[len(key) :])
        if out is not UNRESOLVED:
            return out
        return self._default() if self.value is UNRESOLVED else self.parse(self.value)

    def _default(self) -> Any:
        """Return the declared default, for when an error elsewhere leaves no model to read."""
        if self.info is None or self.info.default_factory_takes_validated_data:
            return UNRESOLVED
        default = self.info.get_default(call_default_factory=True)
        return UNRESOLVED if default is MISSING or default is PydanticUndefined else default


def _find_field(owner: Any, segment: str, outer: Any) -> str | None:
    """Return the name of the field that ``segment`` refers to by name or alias."""
    infos = field_infos(owner, outer)
    if segment in infos:
        return segment
    keys = ((name, input_keys(owner, name, info, outer)) for name, info in infos.items())
    return next((name for name, choices in keys if (segment,) in choices), None)


def item_type(tp: Any, segment: str) -> Any:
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


def _mapping_key(node: Mapping[Any, Any], key: Any) -> Any:
    """Return the key with the text ``key``, such as ``5`` for ``"5"`` in a ``dict[int, X]``."""
    if key in node or not node or isinstance(sample := next(iter(node)), str):
        return key
    with contextlib.suppress(Exception):
        return adapter_for(type(sample)).validate_python(key)
    return key


def _read(node: Any, keys: InputKeys) -> Any:
    for key in keys:
        if isinstance(node, Mapping) and (found := _mapping_key(node, key)) in node:
            node = node[found]
        elif _is_list(node) and str(key).isdecimal() and int(key) < len(node):
            node = node[int(key)]
        else:
            return UNRESOLVED
    return node


def _branch_of(tp: Any, node: Any, outer: Any, *, from_json: bool) -> Any:
    """Return the member of a union that Pydantic picks for a value, else the union itself."""
    parsed = parse_as(tp, node, outer, from_json=from_json)
    if parsed is not UNRESOLVED:
        for choice in union_choices(unwrap(tp)):
            candidate = parse_as(choice, node, outer, from_json=from_json)
            if type(candidate) is type(parsed) and candidate == parsed:
                return structure(choice)
    return tp


def structure(tp: Any) -> Any:
    """Return the type whose fields or items a dotted path goes into."""
    tp = unwrap(tp)
    while isinstance(tp, type) and issubclass(tp, RootModel):
        tp = unwrap(field_infos(tp)["root"].annotation)
    return tp


def _target(
    path: InputKeys,
    names: tuple[str, ...],
    annotation: Any,
    value: Any,
    outer: Any,
    item: FieldTarget | None = None,
    info: FieldInfo | None = None,
    *,
    from_json: bool = False,
    zone: tzinfo | None = None,
) -> FieldTarget:
    dotted = ".".join(map(str, path))
    return FieldTarget(dotted, names, annotation, value, item, outer, info, from_json, zone)


@dataclasses.dataclass(frozen=True, slots=True)
class _Step:
    """The way from a value to one field in it."""

    name: str
    keys: InputKeys
    """Where the input has the field, by its name or an alias."""
    annotation: Any
    value: Any
    info: FieldInfo | None
    rest: list[Any]
    """The segments that are still to follow."""


def _step(node: Any, tp: Any, segments: list[Any], outer: Any, *, by_name: bool) -> _Step:
    """Find the field that the first of ``segments`` refers to, or all of them joined by dots."""
    segment, rest = segments[0], segments[1:]
    whole = "" if _EVERY in rest else ".".join(segments)
    name = _find_field(tp, segment, outer)
    if name is None and whole and (name := _find_field(tp, whole, outer)) is not None:
        rest = []
    if name is None:
        if whole and isinstance(node, Mapping) and whole in node and segment not in node:
            segment, rest = whole, []
        value = _read(node, (segment,))
        return _Step(segment, (segment,), item_type(tp, segment), value, None, rest)
    info = field_infos(tp, outer)[name]
    candidates = input_keys(tp, name, info, outer)
    if by_name and info.validation_alias is not None:
        candidates = [(name,)]
    found = ((keys, _read(node, keys)) for keys in candidates)
    keys, value = next((pair for pair in found if pair[1] is not UNRESOLVED), (None, UNRESOLVED))
    can_have_it = isinstance(node, Mapping) or _is_list(node)
    declared = info if can_have_it else None
    return _Step(name, keys or candidates[0], annotation_of(info), value, declared, rest)


def _items_of(node: Any) -> list[tuple[str, Any]]:
    if isinstance(node, Mapping):
        return [(str(as_plain(key)), value) for key, value in node.items()]
    if _is_list(node) or isinstance(node, (set, frozenset)):
        return [(str(index), value) for index, value in enumerate(node)]
    return []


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
    source = data if isinstance(data, Source) else Source(data)
    by_name = source.by_name
    target_of = partial(_target, from_json=source.from_json, zone=source.zone)

    def _walk(
        node: Any,
        tp: Any,
        segments: list[Any],
        path: InputKeys,
        names: tuple[str, ...],
        item: FieldTarget | None,
        outer: Any,
        info: FieldInfo | None = None,
    ) -> Iterator[FieldTarget]:
        if not segments:
            # A dumped item is at its own place in the model, so it needs no parsing.
            yield target_of(path, names, tp, node, outer, None if by_name else item, info)
            return
        declared, tp = tp, structure(tp)
        if union_choices(tp) and node is not UNRESOLVED:
            if names not in branches:
                union = declared if tp is unwrap(declared) else tp
                branches[names] = _branch_of(union, node, outer, from_json=source.from_json)
            tp = branches[names]
        outer = config_owner(tp, outer)
        segment = segments[0]
        if segment is _EVERY:
            rest = segments[1:]
            for key, value in _items_of(node):
                child = item_type(tp, key)
                inner = target_of((*path, key), (*names, key), child, value, outer)
                yield from _walk(value, child, rest, (*path, key), inner.names, inner, outer)
            return
        is_index = _is_list(node) and segment.isdecimal()
        has_fields = isinstance(node, Mapping) or (_is_list(node) and hasattr(tp, "_fields"))
        if item and node is not UNRESOLVED and not is_index and not has_fields:
            return  # an item of another shape, which Pydantic has already judged
        step = _step(node, tp, segments, outer, by_name=by_name)
        path, names = (*path, *step.keys), (*names, step.name)
        if is_index:
            item = target_of(path, names, step.annotation, step.value, outer)
        yield from _walk(
            step.value, step.annotation, step.rest, path, names, item, outer, step.info
        )

    if isinstance(pattern, str):
        pattern = [_EVERY if part == "*" else part for part in pattern.split(".")]
    return _walk(source.data, cls, list(pattern), (), (), None, None)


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


def _attribute(node: Any, name: str) -> Any:
    """Read a field or an extra value of an object, but not its methods."""
    tp = type(node)
    if name in field_infos(tp) or name in getattr(tp, "model_computed_fields", {}):
        return getattr(node, name, UNRESOLVED)
    extra = getattr(node, "__pydantic_extra__", None) or getattr(node, "__dict__", {})
    return extra.get(name, UNRESOLVED)


def read_validated(validated: Any, names: Sequence[str]) -> Any:
    """Read a field from the validated model by its field names, else ``UNRESOLVED``."""
    node = validated
    for name in names:
        while isinstance(node, RootModel):
            node = node.root
        if isinstance(node, Mapping) or (_is_list(node) and not hasattr(node, "_fields")):
            node = _read(node, (name,))
        else:
            node = _attribute(node, name)
        if node is UNRESOLVED or node is MISSING:
            return UNRESOLVED
    return node


@lru_cache(maxsize=512)
def _list_adapter(tp: Any, outer: Any, _key: Hashable) -> TypeAdapter[Any]:
    # Pydantic takes no config beside a model, dataclass or TypedDict itself, only around one.
    return TypeAdapter(list[tp], config=config_of(outer))


def parse_as(annotation: Any, value: Any, outer: Any = None, *, from_json: bool = False) -> Any:
    """Validate value against a declared type; return UNRESOLVED if impossible or invalid.

    ``outer`` is the type whose Pydantic config applies, as ``config_owner`` returns it.
    """
    if annotation is UNRESOLVED:
        return UNRESOLVED
    try:
        adapter = _list_adapter(annotation, outer, type_key(annotation))
    except Exception:
        try:  # unhashable annotation metadata, or a config that this type refuses
            adapter = TypeAdapter(list[annotation])
        except Exception:
            return UNRESOLVED

    def _as_json() -> Any:
        return adapter.validate_json(to_json([value], inf_nan_mode="constants"))[0]

    def _as_python() -> Any:
        return adapter.validate_python([value])[0]

    # Strict types take a date or UUID as text only from JSON, and what isn't JSON only from Python.
    for parse in (_as_json, _as_python) if from_json else (_as_python, _as_json):
        with contextlib.suppress(Exception):  # a validator for another union member may do anything
            return parse()
    return UNRESOLVED


def _choose_branch(choices: list[Any], label: str) -> Any:
    """Return the union member that Pydantic's error label names, else UNRESOLVED."""
    for choice in choices:
        tp = structure(choice)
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
        tp = structure(tp)
        choices = union_choices(tp)
        if choices and isinstance(segment, str):
            tp = _choose_branch(choices, segment)
            continue
        out.append(str(segment))
        outer = config_owner(tp, outer)
        name = _find_field(tp, str(segment), outer)
        tp = item_type(tp, str(segment)) if name is None else declared_fields(tp)[name]
    return out
