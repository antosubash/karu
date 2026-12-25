"""Models whose rows belong to a team, a customer or another tenant, and never mix.

Every statement of a session is limited to the current tenant, and every row it saves is checked.
``karu.db._tenants`` refuses a statement that SQLAlchemy could not limit, so that a gap is an error
and not a leak.
"""

from __future__ import annotations

from typing import Any, ClassVar, cast

import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.orm import Mapper, ORMExecuteState, Session, with_loader_criteria

from karu._internal.scope import ignores_tenants
from karu.db._tenants import (
    CHECKED,
    OWNED,
    CurrentTenant,
    TenantError,
    current_tenant,
    explain,
    home_of,
)
from karu.orm.model import Model, _KeywordDataclass

__all__ = [
    "TenantError",
    "TenantOwned",
    "belongs_elsewhere",
    "claim_new_rows",
    "limit_to_tenant",
    "refuse_bulk",
    "refuse_other_tenant",
    "tenant_condition",
]


class _TenantKey:
    """The column that names the tenant, also of an ``aliased()`` model."""

    def __get__(self, instance: object, owner: type[TenantOwned]) -> Any:
        name = getattr(owner, "__tenant_column__", None)
        # SQLAlchemy also tries the filter on TenantOwned itself, once.
        return sa.column("tenant") if name is None else getattr(owner, name)


class _TenantParameter:
    """What the column must be equal to."""

    def __get__(self, instance: object, owner: type[TenantOwned]) -> Any:
        if not hasattr(owner, "__tenant_column__"):
            return sa.bindparam("tenant", None, unique=True)
        # SQLAlchemy calls callable_ to find the objects of the session that an update() changes.
        return sa.bindparam(
            "tenant",
            type_=CurrentTenant(owner),
            callable_=lambda: current_tenant(owner),
            unique=True,
        )


class TenantOwned(_KeywordDataclass, kw_only=True, eq=False, repr=False):
    """Keep the rows of each tenant apart. Make a mixin of it that knows the current one::

        class CompanyOwned(orm.TenantOwned, kw_only=True, eq=False, repr=False):
            __tenant_column__ = "company_id"
            company_id: Mapped[int] = mapped_column(init=False)

            @classmethod
            def current_tenant(cls) -> int:
                return auth.require_user(User).company_id

    Queries, relations and bulk statements of a session then only reach the rows of the current
    tenant. A new row gets it, and a row of another one can't be saved or deleted. Raise a
    ``TenantError`` when there is no tenant. ``orm.all_tenants()`` turns this off for a block.
    """

    #: The name of the attribute that holds the tenant's key.
    __tenant_column__: ClassVar[str]
    __tenant_key__: ClassVar[Any] = _TenantKey()
    __tenant_parameter__: ClassVar[Any] = _TenantParameter()

    @classmethod
    def current_tenant(cls) -> Any:
        """Return the key of the current tenant, or raise a ``TenantError``."""
        raise NotImplementedError(f"{cls.__name__} doesn't say which tenant is the current one.")


_OF_CURRENT_TENANT = with_loader_criteria(
    TenantOwned,
    lambda model: model.__tenant_key__ == model.__tenant_parameter__,
    include_aliases=True,
)


def tenant_condition(model: type[Any], column: Any = None) -> sa.ColumnElement[bool] | None:
    """Return the condition for the rows of the current tenant, or ``None`` if there is none.

    It is for a statement that no session sends. ``column`` is the tenant's column in it.
    """
    if not issubclass(model, TenantOwned) or ignores_tenants():
        return None
    return (model.__tenant_key__ if column is None else column) == model.__tenant_parameter__


def limit_to_tenant(state: ORMExecuteState) -> None:
    """Limit a statement of a session to the current tenant, and have the result checked."""
    if not TenantOwned.__subclasses__():
        return
    statement = cast(Any, state.statement)
    if _OF_CURRENT_TENANT in statement._with_options:  # an earlier query of the object had it
        statement = state.statement = statement.options()
        statement._with_options = tuple(
            option for option in statement._with_options if option is not _OF_CURRENT_TENANT
        )
    if ignores_tenants():
        return
    _refuse_change(state)
    mapper = state.bind_mapper
    reloaded: list[Any] = []
    if state.is_column_load and mapper is not None:  # its row can bring those of child tables
        reloaded = [table for each in mapper.self_and_descendants for table in each.tables]
    state.update_execution_options(**{CHECKED: tuple(reloaded)})
    if not state.is_insert:
        state.statement = statement.options(_OF_CURRENT_TENANT)


def belongs_elsewhere(row: object) -> bool:
    """Return whether a loaded object is a row of another tenant."""
    return (
        isinstance(row, TenantOwned)
        and not ignores_tenants()
        and _key_of(row) != current_tenant(type(row))
    )


def claim_new_rows(session: Session) -> None:
    """Give new rows the current tenant, before anything listens to their creation."""
    if ignores_tenants():
        return
    for row in session.new:
        if isinstance(row, TenantOwned) and _key_of(row) is None:
            setattr(row, row.__tenant_column__, current_tenant(type(row)))


@event.listens_for(TenantOwned, "instrument_class", propagate=True)
def _mark_table(mapper: Mapper[Any], model: type[TenantOwned]) -> None:
    parent = mapper.inherits
    if parent is not None and not mapper.concrete and not issubclass(parent.class_, TenantOwned):
        raise TenantError(
            f"{parent.class_.__name__} also finds the rows of {model.__name__}, so it needs the "
            "tenant mixin too."
        )
    if isinstance(mapper.local_table, sa.Table):
        mapper.local_table.info.setdefault(OWNED, model)  # subclasses can share it


@event.listens_for(Model, "mapper_configured", propagate=True)
def _refuse_secondary(mapper: Mapper[Any], model: type[Any]) -> None:
    """Refuse a relation that would add and delete a tenant's rows without anything checking."""
    for relation in mapper.relationships:
        secondary = relation.secondary
        if isinstance(secondary, sa.Table) and OWNED in secondary.info and not relation.viewonly:
            owned = secondary.info[OWNED].__name__
            raise TenantError(
                f"{model.__name__}.{relation.key} can't use the table of {owned} as its "
                f"secondary table. Make a relation to {owned} instead."
            )


@event.listens_for(TenantOwned, "before_insert", propagate=True)
def _before_insert(_mapper: object, _connection: object, row: TenantOwned) -> None:
    if ignores_tenants():
        return
    if _key_of(row) is None:  # a listener added it during the flush
        setattr(row, row.__tenant_column__, current_tenant(type(row)))
    refuse_other_tenant(row)


@event.listens_for(TenantOwned, "before_update", propagate=True)
def _before_update(_mapper: object, _connection: object, row: TenantOwned) -> None:
    if ignores_tenants():
        return
    state: Any = sa.inspect(row)
    if state.attrs[row.__tenant_column__].history.has_changes():
        raise TenantError(
            f"A saved {type(row).__name__} can't move to another tenant. "
            "If that is right, save it inside orm.all_tenants()."
        )
    refuse_other_tenant(row)


@event.listens_for(TenantOwned, "before_delete", propagate=True)
def _before_delete(_mapper: object, _connection: object, row: TenantOwned) -> None:
    refuse_other_tenant(row)


def _key_of(row: TenantOwned) -> Any:
    return getattr(row, row.__tenant_column__)


def refuse_other_tenant(row: object) -> None:
    """Raise an error if an object is a row of another tenant."""
    if belongs_elsewhere(row):
        raise TenantError(f"This {type(row).__name__} belongs to another tenant.")


def refuse_bulk(model: type[Any]) -> None:
    """Refuse a method that saves rows without the listeners that check them."""
    if issubclass(model, TenantOwned) and not ignores_tenants():
        raise TenantError(
            f"The bulk methods of a session don't check the tenant of {model.__name__}. Use "
            "session.add_all(), or orm.all_tenants()."
        )


def _refuse_change(state: ORMExecuteState) -> None:
    """Refuse a change that SQLAlchemy sends like a flush, or that it can't limit on SQLite."""
    mapper = state.bind_mapper
    if mapper is None or not isinstance(mapper.local_table, sa.Table):
        return
    model = mapper.local_table.info.get(OWNED)
    if model is None or not (state.is_insert or state.is_update or state.is_delete):
        return
    is_by_key = state.is_insert or (state.is_update and state.is_executemany)
    if is_by_key or home_of(model) is not mapper.local_table:
        raise TenantError(explain(model.__name__, "change"))
