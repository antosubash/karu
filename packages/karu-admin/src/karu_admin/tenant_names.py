"""Names for tenants whose model the panel doesn't list, such as the teams of a record."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from karu import orm
from karu.auth import Ability
from karu.orm import hidden_fields
from sqlalchemy.orm import ColumnProperty, InstrumentedAttribute, Mapper

from karu_admin.fields import Field
from karu_admin.sensitive import is_secret, is_text
from karu_admin.tenants import reads_tenants

__all__ = ["TenantName", "tenant_name_of", "tenant_names_of"]


@dataclass(frozen=True, slots=True)
class TenantName:
    """How to name the tenants of one kind, for those whom ``can_view`` lets in.

    It has what naming a record and offering a list of them needs of a ``Section``.
    """

    model: type[Any]
    key: InstrumentedAttribute[Any]
    title: Field
    can_view: Ability[Any]
    reads_tenants: bool
    tenant: str | None = None
    """A tenant doesn't belong to another one, as far as the panel can tell."""


def tenant_names_of(
    declared: Iterable[tuple[Mapping[type[Any], InstrumentedAttribute[Any]], Ability[Any], str]],
) -> Mapping[type[Any], TenantName]:
    """Check the ``tenant_names=`` of every ``AdminPages`` and return them by mixin."""
    found: dict[type[Any], TenantName] = {}
    for names, can_view, where in declared:
        for mixin, column in names.items():
            said = f"{where}: tenant_names="
            if not (isinstance(mixin, type) and issubclass(mixin, orm.TenantOwned)) or (
                mixin is orm.TenantOwned
            ):
                raise ValueError(f"{said} takes subclasses of orm.TenantOwned, got {mixin!r}.")
            if mixin in found:
                raise ValueError(f"{said} names {mixin.__name__} a second time.")
            found[mixin] = _tenant_name(column, can_view, said)
    return found


def _tenant_name(
    column: InstrumentedAttribute[Any], can_view: Ability[Any], said: str
) -> TenantName:
    mapper: Mapper[Any] = sa.inspect(column.class_)
    model = mapper.class_
    attr = mapper.attrs[column.key]
    if not isinstance(attr, ColumnProperty) or not is_text(column):
        raise ValueError(f"{said} needs a text column that names a record, not {column}.")
    if column.key in hidden_fields(model):
        raise ValueError(f"{said}{column} is hidden or encrypted, so the panel can't show it.")
    if is_secret(attr):
        raise ValueError(f"{said}{column} sounds secret, so the panel doesn't name records by it.")
    if len(mapper.primary_key) != 1:
        raise ValueError(f"{said} can't name a {model.__name__}: its key has several columns.")
    key = mapper.get_property_by_column(mapper.primary_key[0]).key
    title = Field(name=column.key, label=column.key, column=column, sortable=True)
    return TenantName(
        model=model,
        key=getattr(model, key),
        title=title,
        can_view=can_view,
        reads_tenants=reads_tenants(model),
    )


def tenant_name_of(model: type[Any], names: Mapping[type[Any], TenantName]) -> TenantName | None:
    """Return how to name the tenant of a record of ``model``, if someone said."""
    return next((names[base] for base in model.__mro__ if base in names), None)
