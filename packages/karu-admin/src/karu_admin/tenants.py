"""Models with ``orm.TenantOwned``, of which the panel shows the rows of every tenant.

Only the panel's own statements run inside ``orm.all_tenants()``. The app's rules, titles, form
checks and constructors run outside of it. Its model events are part of saving, so they run as
that does: inside of it for a model that reads rows of tenants and for every deletion, because
that can change the rows of tenants, and outside of it for any other model.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, nullcontext, suppress
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from karu import orm
from karu.i18n import gettext as _
from karu.validation import Custom, Exists, Rule, ValidationContext
from sqlalchemy.exc import NoReferencedTableError, NoReferenceError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import ColumnProperty, Mapper, RelationshipProperty, defer, lazyload
from sqlalchemy.sql import visitors

__all__ = [
    "AcrossTenants",
    "ExistsForCurrentTenant",
    "InTenant",
    "across",
    "in_tenant",
    "is_same_kind",
    "owned_target",
    "reads_tenants",
    "save",
    "tenant_of",
    "without_tenants",
]

_MOST_FLUSHES = 100
"""When SQLAlchemy gives up too, on hooks that never stop changing records."""


def across(yes: bool) -> AbstractContextManager[None]:
    """Reach the rows of every tenant in the block, if ``yes``. Run no code of the app in it."""
    return orm.all_tenants() if yes else nullcontext()


def tenant_of(model: type[Any]) -> str | None:
    """Return the attribute that names the tenant of a record, or None if it has none."""
    return model.__tenant_column__ if issubclass(model, orm.TenantOwned) else None


def reads_tenants(model: type[Any]) -> bool:
    """Return whether a query for the model reads rows of tenants, also for one of its columns."""
    if issubclass(model, orm.TenantOwned):
        return True
    mapper, owned = sa.inspect(model), _owned_tables()
    if not owned.keys().isdisjoint(mapper.tables):
        raise ValueError(
            f"{model.__name__} is stored in a table with the rows of tenants, so the panel can "
            "only show it if it has the tenant mixin too."
        )
    return any(_is_query_for(owned, attr) for attr in mapper.column_attrs)


def without_tenants(model: type[Any]) -> list[Any]:
    """Return the options that load a shared record without anything that belongs to tenants.

    The app didn't say that its rules may see that. A relation is left out if loading it would
    also load rows of tenants, no matter how many relations further on.
    """
    root, owned = sa.inspect(model), _owned_tables()
    options: list[Any] = []
    for mapper in root.self_and_descendants:  # a query for a parent finds its children too
        for relation in mapper.relationships:
            is_new = mapper is root or relation.parent is mapper
            if is_new and _is_eager(relation) and _loads_tenants(relation, owned, set()):
                options.append(lazyload(getattr(mapper.class_, relation.key)))
        if mapper is not root:  # the panel shows the columns of the root, if can_view allows it
            options += [
                defer(getattr(mapper.class_, attr.key))
                for attr in mapper.column_attrs
                if attr.parent is mapper and _is_query_for(owned, attr)
            ]
    return options


def _is_eager(relation: RelationshipProperty[Any]) -> bool:
    return relation.lazy in (False, "joined", "selectin", "subquery", "immediate")


def _loads_tenants(
    relation: RelationshipProperty[Any],
    owned: Mapping[Any, type[Any]],
    seen: set[RelationshipProperty[Any]],
) -> bool:
    """Return whether loading a relation reads rows of tenants, also through what it leads to."""
    if relation in seen:
        return False
    seen.add(relation)
    parts = (relation.primaryjoin, relation.secondaryjoin, relation.secondary)
    if _names_any(owned, *parts, relation.entity.selectable, *(relation.order_by or ())):
        return True
    return any(
        not owned.keys().isdisjoint(mapper.tables)
        or any(not attr.deferred and _is_query_for(owned, attr) for attr in mapper.column_attrs)
        or any(_is_eager(r) and _loads_tenants(r, owned, seen) for r in mapper.relationships)
        for mapper in relation.mapper.self_and_descendants
    )


def _is_query_for(owned: Mapping[Any, type[Any]], attr: ColumnProperty[Any]) -> bool:
    """Return whether a ``column_property()`` holds a query for rows of tenants."""
    return not isinstance(attr.expression, sa.Column) and _names_any(owned, attr.expression)


def _names_any(owned: Mapping[Any, type[Any]], *parts: Any) -> bool:  # noqa: ANN401 - of SQL
    return any(
        isinstance(each, sa.Table) and each in owned
        for part in parts
        if part is not None
        for each in visitors.iterate(part)
    )


def _owned_tables() -> dict[Any, type[Any]]:
    """Return the tables with the rows of tenants, and the model of each."""
    found, queue = dict[Any, type[Any]](), orm.TenantOwned.__subclasses__()
    while queue:
        model = queue.pop()
        queue += model.__subclasses__()
        mapper = sa.inspect(model, raiseerr=False)
        # A class for some rows of a table is no place to look for all of them.
        if isinstance(mapper, Mapper) and not mapper.single:
            found[mapper.local_table] = model
    return found


def owned_target(column: Any) -> tuple[type[Any], str] | None:  # noqa: ANN401 - an attribute
    """Return the tenant's model that a foreign key refers to, and the attribute in it.

    It finds models that the panel doesn't show, whose records a form can refer to by their key.
    """
    owned = _owned_tables()
    for key in getattr(column, "foreign_keys", ()):
        try:
            target = key.column
        except NoReferencedTableError:  # the app has no model for that table
            continue
        if model := owned.get(target.table):
            return model, sa.inspect(model).get_property_by_column(target).key
    return None


def is_same_kind(one: type[Any], other: type[Any]) -> bool:
    """Return whether two models belong to the same kind of tenant, such as both to a company.

    They do if they have the same mixin. Without that they do unless their keys are known to lead
    to different tables: a check too many is an error that someone sees, and one too few isn't.
    """
    if _mixin(one) == _mixin(other):
        return True
    mine, theirs = _tenants_keys(one), _tenants_keys(other)
    return not mine or not theirs or not mine.isdisjoint(theirs)


def _mixin(model: type[Any]) -> list[type[Any]]:
    """Return the classes that say which tenant is the current one and which column names it."""
    names = ("current_tenant", "__tenant_column__")
    return [next(cls for cls in model.__mro__ if name in vars(cls)) for name in names]


def _tenants_keys(model: type[Any]) -> set[str]:
    """Follow the foreign keys of the tenant's column to the key of the tenant itself.

    They can take a detour: ``(company_id, order_id)`` can refer to an order, and only the order's
    ``company_id`` to the company. This is empty if they don't end at the key of a table.
    """
    found, seen = set[str](), set[Any]()
    queue: list[Any] = [sa.inspect(model).columns[tenant_of(model)]]
    while queue:
        column = queue.pop()
        if column in seen:
            continue
        seen.add(column)
        if not column.foreign_keys and column.primary_key and len(column.table.primary_key) == 1:
            found.add(f"{column.table.fullname}.{column.name}")
        for key in column.foreign_keys:
            with suppress(NoReferenceError):  # the app has no model for that table
                queue.append(key.column)
    return found


async def save(session: AsyncSession, *, of_tenants: bool) -> None:
    """Send all changes now, so that nothing is left for the end of the transaction.

    The app's model events run here, and see the rows of every tenant too if ``of_tenants``. They
    can change more records, which are sent too.
    """
    with across(of_tenants):
        for _attempt in range(_MOST_FLUSHES):
            if not (session.new or session.dirty or session.deleted):
                return
            await session.flush()


@dataclass(frozen=True, slots=True)
class InTenant:
    """A rule that has to know the tenant of the record. Make one with ``in_tenant()``."""

    build: Callable[[Any], Rule | Callable[..., Any]]

    def check(self, value: Any, ctx: ValidationContext) -> Any:  # noqa: ANN401 - as a rule's
        """Refuse to run without the panel, which says what the tenant is."""
        del value, ctx
        raise RuntimeError("in_tenant() only works in Resource(rules=...) of a tenant's model.")


def in_tenant(build: Callable[[Any], Rule | Callable[..., Any]]) -> InTenant:
    """Check a field with a rule that is made for the tenant of the record::

        field("number", in_tenant(lambda key: Unique(Invoice, where={"company_id": key})))

    The rule sees the rows of every tenant, so ``where=`` has to name the one. It can be all that
    ``field()`` takes, also a function. The key is ``None`` for a record that has no tenant, and for
    a new one that is a tenant itself and gets its key when it is saved.
    """
    return InTenant(build)


@dataclass(frozen=True, slots=True)
class AcrossTenants:
    """Lets a rule see the rows of every tenant."""

    rule: Any
    """All that ``field()`` takes."""

    async def check(self, value: Any, ctx: ValidationContext) -> Any:  # noqa: ANN401 - as a rule's
        with orm.all_tenants():
            return await Custom(self.rule).check(value, ctx)


class ExistsForCurrentTenant(Exists):
    """For someone who may not see the records of every tenant, so they learn nothing of them."""

    async def check(self, value: Any, ctx: ValidationContext) -> str | None:  # noqa: ANN401
        try:
            return await super().check(value, ctx)
        except orm.TenantError:
            return _("One of these values refers to a record that doesn't exist.")
