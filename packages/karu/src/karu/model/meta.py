"""ModelSpec, Model base mixin, identity comparison, and @model.dataclass decorator."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, ClassVar, dataclass_transform, overload

from karu.crypt.types import Encrypted, Hidden
from karu.model._columns import (
    MODEL_INTERNAL_SLOTS as _MODEL_INTERNAL_SLOTS,
)
from karu.model._columns import (
    Column,
    check_misplaced_relations,
    contains_wrapper,
    created_at_col,
    encrypted,
    hidden,
    infer_table_name,
    inject_internal_slots,
    json_col,
    merge_column_meta,
    pk,
    resolve_type_hints,
    soft_delete_col,
    ulid_pk,
    unwrap_annotated,
    updated_at_col,
    uuid7_pk,
)
from karu.model._columns import (
    supports_internal_slot as _supports_internal_slot,
)
from karu.model._pydantic import hide_from_pydantic

__all__ = [
    "Column",
    "Model",
    "ModelSpec",
    "aggregate",
    "created_at_col",
    "dataclass",
    "encrypted",
    "hidden",
    "is_same",
    "json_col",
    "model_spec",
    "pk",
    "soft_delete_col",
    "ulid_pk",
    "updated_at_col",
    "uuid7_pk",
]


def _find_route_key_field(spec: ModelSpec) -> str:
    route_key_name = getattr(spec.model_cls, "__route_key__", None)
    if not isinstance(route_key_name, str) or not route_key_name:
        return spec.pk_field
    if route_key_name in spec.field_to_column:
        return route_key_name
    return spec.column_to_field.get(route_key_name, spec.pk_field)


def _init_model_slots(self: Any) -> None:
    for slot_name, default_val in (
        ("_karu_db_id", None),
        ("_karu_loaded_relations", frozenset()),
        ("_karu_aggregates", None),
        ("_karu_pivot", None),
    ):
        if _supports_internal_slot(self, slot_name) and not hasattr(self, slot_name):
            object.__setattr__(self, slot_name, default_val)


@dataclass(frozen=True, slots=True)
class ModelSpec:
    """Immutable metadata describing a Karu @model.dataclass mapping."""

    model_cls: type[Any]
    table: str
    pk_field: str
    pk_column: str
    pk_meta: Column
    field_to_column: MappingProxyType[str, str]
    column_to_field: MappingProxyType[str, str]
    field_meta: MappingProxyType[str, Column]
    field_types: MappingProxyType[str, Any]
    created_at_field: str | None
    updated_at_field: str | None
    deleted_at_field: str | None
    hidden_fields: frozenset[str]
    encrypted_fields: frozenset[str]
    json_fields: frozenset[str]
    relation_fields: MappingProxyType[str, Any]

    @property
    def primary_key(self) -> str:
        """Alias for pk_field used by karu.factory."""
        return self.pk_field


class Model:
    """Lightweight slotted base mixin for Karu dataclass models (no ActiveRecord or session)."""

    __slots__ = _MODEL_INTERNAL_SLOTS
    __karu_model_spec__: ClassVar[ModelSpec]
    __karu_hidden_fields__: ClassVar[frozenset[str]] = frozenset()
    __karu_relation_fields__: ClassVar[frozenset[str]] = frozenset()
    __route_key__: ClassVar[str | None] = None
    _karu_hidden_fields: ClassVar[frozenset[str]] = frozenset()
    _karu_relation_fields: ClassVar[frozenset[str]] = frozenset()

    def route_key_name(self) -> str:
        """Return the route parameter name used for URL generation and binding."""
        explicit = getattr(type(self), "__route_key__", None)
        if isinstance(explicit, str) and explicit:
            return explicit
        return model_spec(type(self)).pk_column

    def route_key(self) -> str | int:
        """Return the route parameter value for this model instance."""
        spec = model_spec(type(self))
        field_name = _find_route_key_field(spec)
        val = getattr(self, field_name)
        if val is None:
            raise ValueError(f"{type(self).__name__}.{field_name} is None; cannot build route key.")
        return val if isinstance(val, (str, int)) and not isinstance(val, bool) else str(val)

    def relation_loaded(self, name: str) -> bool:
        """Return True if the named relation has been eagerly or explicitly loaded."""
        return name in getattr(self, "_karu_loaded_relations", frozenset())

    def is_same(self, other: Any) -> bool:
        """Return True when both instances share exact type, non-None PK, and DB identity."""
        return is_same(self, other)


def is_same(a: Any, b: Any) -> bool:
    """Compare two model instances by exact type, non-None PK, and DB identity."""
    if a is None or b is None or type(a) is not type(b):
        return False
    spec = getattr(type(a), "__karu_model_spec__", None)
    if spec is None:
        return False
    pk_a = getattr(a, spec.pk_field, None)
    pk_b = getattr(b, spec.pk_field, None)
    if pk_a is None or pk_b is None or pk_a != pk_b:
        return False
    db_a = getattr(a, "_karu_db_id", None)
    db_b = getattr(b, "_karu_db_id", None)
    if db_a is not None and db_b is not None:
        return db_a == db_b
    return True


def model_spec(cls_or_instance: Any) -> ModelSpec:
    """Return the ModelSpec for a Karu model class or instance."""
    cls = cls_or_instance if isinstance(cls_or_instance, type) else type(cls_or_instance)
    spec = getattr(cls, "__karu_model_spec__", None)
    if not isinstance(spec, ModelSpec):
        raise TypeError(f"{cls.__qualname__} is not a @karu.model.dataclass model.")
    return spec


def aggregate(instance: Any, name: str, default: Any = None) -> Any:
    """Read an annotated aggregate value (count, sum, avg, min, max) from a hydrated model."""
    aggs: dict[str, Any] | None = getattr(instance, "_karu_aggregates", None)
    return aggs.get(name, default) if aggs else default


def _wrap_post_init(cls: type[Any]) -> None:
    existing = cls.__dict__.get("__post_init__")

    def _post_init(self: Any, *args: Any, **kwargs: Any) -> None:
        _init_model_slots(self)
        if existing is not None:
            existing(self, *args, **kwargs)

    cls.__post_init__ = _post_init


def _build_spec(cls: type[Any], table: str | None) -> ModelSpec:
    hints = resolve_type_hints(cls)
    f2c: dict[str, str] = {}
    c2f: dict[str, str] = {}
    fmeta: dict[str, Column] = {}
    ftypes: dict[str, Any] = {}
    rels: dict[str, Any] = {}
    hidden_f: set[str] = set()
    enc_f: set[str] = set()
    json_f: set[str] = set()
    pk_f: str | None = None
    created_f: str | None = None
    updated_f: str | None = None
    deleted_f: str | None = None

    for dc_field in dataclasses.fields(cls):
        name = dc_field.name
        if name.startswith("_karu_"):
            continue
        base_type, extra = unwrap_annotated(hints.get(name, Any))
        col_meta, rel_meta = merge_column_meta(extra)
        ftypes[name] = base_type
        if rel_meta is not None:
            rels[name] = rel_meta
            continue
        db_col = col_meta.name or name
        f2c[name], c2f[db_col], fmeta[name] = db_col, name, col_meta
        pk_f = name if col_meta.primary_key else pk_f
        if col_meta.hidden or contains_wrapper(base_type, Hidden):
            hidden_f.add(name)
        if col_meta.encrypted or contains_wrapper(base_type, Encrypted):
            enc_f.add(name)
        if col_meta.json:
            json_f.add(name)
        if col_meta.created_at or (created_f is None and name == "created_at"):
            created_f = name
        if col_meta.updated_at or (updated_f is None and name == "updated_at"):
            updated_f = name
        if col_meta.deleted_at or (deleted_f is None and name == "deleted_at"):
            deleted_f = name

    check_misplaced_relations(cls, hints, rels)
    if pk_f is None:
        if "id" in f2c:
            pk_f = "id"
        else:
            raise ValueError(
                f"Model {cls.__qualname__} must declare a primary key field "
                "(named 'id' or annotated with pk() / uuid7_pk() / ulid_pk())."
            )
    return ModelSpec(
        model_cls=cls,
        table=table or infer_table_name(cls),
        pk_field=pk_f,
        pk_column=f2c[pk_f],
        pk_meta=fmeta[pk_f],
        field_to_column=MappingProxyType(f2c),
        column_to_field=MappingProxyType(c2f),
        field_meta=MappingProxyType(fmeta),
        field_types=MappingProxyType(ftypes),
        created_at_field=created_f,
        updated_at_field=updated_f,
        deleted_at_field=deleted_f,
        hidden_fields=frozenset(hidden_f),
        encrypted_fields=frozenset(enc_f),
        json_fields=frozenset(json_f),
        relation_fields=MappingProxyType(rels),
    )


@dataclass_transform(kw_only_default=True)
@overload
def dataclass[M](cls: type[M]) -> type[M]: ...


@dataclass_transform(kw_only_default=True)
@overload
def dataclass[M](
    cls: None = None, *, table: str | None = None, kw_only: bool = True, slots: bool = True
) -> Callable[[type[M]], type[M]]: ...


@dataclass_transform(kw_only_default=True)
def dataclass[M](
    cls: type[M] | None = None,
    *,
    table: str | None = None,
    kw_only: bool = True,
    slots: bool = True,
) -> type[M] | Callable[[type[M]], type[M]]:
    """Decorate a class as a Karu stateless model dataclass with attached ModelSpec."""

    def wrap(target: type[M]) -> type[M]:
        use_slots = slots and "__slots__" not in target.__dict__
        if not dataclasses.is_dataclass(target):
            if use_slots:
                target = inject_internal_slots(target)
            _wrap_post_init(target)
            target = dataclasses.dataclass(kw_only=kw_only, slots=use_slots)(target)
        spec = _build_spec(target, table)
        rel_names = frozenset(spec.relation_fields.keys())
        target_any: Any = target
        target_any.__karu_model_spec__ = spec
        target_any._karu_hidden_fields = spec.hidden_fields
        target_any.__karu_hidden_fields__ = spec.hidden_fields
        target_any._karu_relation_fields = rel_names
        target_any.__karu_relation_fields__ = rel_names
        hide_from_pydantic(target, spec.hidden_fields)
        return target

    return wrap(cls) if cls is not None else wrap
