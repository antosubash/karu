"""Models with ``orm.TenantOwned``, of which the panel shows the rows of every tenant.

Only the panel's own statements run inside ``orm.all_tenants()``. The app's rules, titles, form
checks and constructors run outside of it. Its model events are part of saving, so they run as
that does: inside of it for a model that reads rows of tenants and for every deletion, because
that can change the rows of tenants, and outside of it for any other model.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, nullcontext, suppress
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from karu import orm
from karu.i18n import gettext as _
from karu.validation import Custom, Exists, Rule, ValidationContext
from sqlalchemy.exc import NoReferencedTableError, NoReferenceError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import ColumnProperty, Load, Mapper, RelationshipProperty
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

_UNIQUE_CONSTRAINTS = (sa.PrimaryKeyConstraint, sa.UniqueConstraint)

_KEEP_OPTIONS = ("joined", "selectin")
"""The ways to load a relation that pass on the options for what comes after it in every case.

``"subquery"`` can drop them. A relation that is loaded in any other way is left out as a whole.
"""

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

    The app didn't say that its rules may see that. Only the part that reads rows of tenants is
    left out, no matter how many relations further on. What leads to it is still loaded, because
    the app's rules and events may need it.
    """
    root, owned = sa.inspect(model), _owned_tables()
    options: list[Any] = []
    for mapper in root.self_and_descendants:  # a query for a parent finds its children too
        for relation in mapper.relationships:
            if mapper is root or relation.parent is mapper:
                options += _cuts(relation, mapper, (), {root}, owned)
        if mapper is not root:  # the panel shows the columns of the root, if can_view allows it
            options += _deferred(mapper, (), owned)
    return options


def _cuts(
    relation: RelationshipProperty[Any],
    parent: Mapper[Any],
    path: tuple[Any, ...],
    above: set[Mapper[Any]],
    owned: Mapping[Any, type[Any]],
) -> Iterator[Any]:
    """Yield the options for what a relation loads, where ``path`` leads to its parent."""
    if not _is_eager(relation) or not _loads_tenants(relation, owned, set()):
        return
    path = (*path, getattr(parent.class_, relation.key))
    target = relation.mapper
    children = [mapper for mapper in target.self_and_descendants if mapper is not target]
    if (
        relation.lazy not in _KEEP_OPTIONS
        or _joins_tenants(relation, owned)
        or target in above  # it would go round in a circle
        or relation.entity is not target  # options can't name what an alias leads to
        or any(_leads_to_tenants(child, owned, set()) for child in children)
    ):
        yield _option(path[:-1], "lazyload", path[-1])
        return
    yield from _deferred(target, path, owned)
    for further in target.relationships:
        yield from _cuts(further, target, path, {*above, target}, owned)


def _deferred(
    mapper: Mapper[Any], path: tuple[Any, ...], owned: Mapping[Any, type[Any]]
) -> Iterator[Any]:
    """Yield the options that leave out each ``column_property()`` over rows of tenants."""
    for attr in mapper.column_attrs:
        if _is_query_for(owned, attr) and (path or attr.parent is mapper):
            yield _option(path, "defer", getattr(mapper.class_, attr.key))


def _option(path: tuple[Any, ...], name: str, attribute: Any) -> Any:  # noqa: ANN401 - of a model
    """Return a loader option by its name for an attribute at the end of a path."""
    option = Load(path[0].class_ if path else attribute.class_)
    for step in path:
        option = option.defaultload(step)
    return getattr(option, name)(attribute)


def _is_eager(relation: RelationshipProperty[Any]) -> bool:
    return relation.lazy in (False, "joined", "selectin", "subquery", "immediate")


def _joins_tenants(relation: RelationshipProperty[Any], owned: Mapping[Any, type[Any]]) -> bool:
    """Return whether the query for a relation itself reads rows of tenants."""
    parts = (relation.primaryjoin, relation.secondaryjoin, relation.secondary)
    return _names_any(owned, *parts, relation.entity.selectable, *(relation.order_by or ()))


def _loads_tenants(
    relation: RelationshipProperty[Any],
    owned: Mapping[Any, type[Any]],
    seen: set[RelationshipProperty[Any]],
) -> bool:
    """Return whether loading a relation reads rows of tenants, also through what it leads to."""
    if relation in seen:
        return False
    seen.add(relation)
    return _joins_tenants(relation, owned) or any(
        _leads_to_tenants(mapper, owned, seen) for mapper in relation.mapper.self_and_descendants
    )


def _leads_to_tenants(
    mapper: Mapper[Any],
    owned: Mapping[Any, type[Any]],
    seen: set[RelationshipProperty[Any]],
) -> bool:
    # A deferred column counts too: the panel asks for all columns.
    return (
        not owned.keys().isdisjoint(mapper.tables)
        or any(_is_query_for(owned, attr) for attr in mapper.column_attrs)
        or any(_is_eager(r) and _loads_tenants(r, owned, seen) for r in mapper.relationships)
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
    mine, theirs = _tenants_tables(one), _tenants_tables(other)
    return not mine or not theirs or not mine.isdisjoint(theirs)


def _mixin(model: type[Any]) -> list[type[Any]]:
    """Return the classes that say which tenant is the current one and which column names it."""
    names = ("current_tenant", "__tenant_column__")
    return [next(cls for cls in model.__mro__ if name in vars(cls)) for name in names]


def _tenants_tables(model: type[Any]) -> set[Any]:
    """Follow the foreign keys of the tenant's column to the table of the tenant itself.

    They can take a detour: ``(company_id, order_id)`` can refer to an order, and only the order's
    ``company_id`` to the company. This is empty if they don't end at a column that names one row.
    """
    found, seen = set[Any](), set[Any]()
    queue: list[Any] = [sa.inspect(model).columns[tenant_of(model)]]
    while queue:
        column = queue.pop()
        if column in seen:
            continue
        seen.add(column)
        if not column.foreign_keys and _names_one_row(column):
            found.add(column.table)  # and not the column: it can have an address beside its id
        for key in column.foreign_keys:
            with suppress(NoReferenceError):  # the app has no model for that table
                queue.append(key.column)
    return found


def _names_one_row(column: sa.Column[Any]) -> bool:
    """Return whether no two rows of its table can have the same value in a column."""
    table = column.table
    if not isinstance(table, sa.Table):
        return False
    unique = [c.columns for c in table.constraints if isinstance(c, _UNIQUE_CONSTRAINTS)]
    unique += [index.columns for index in table.indexes if index.unique]
    return any(list(columns) == [column] for columns in unique)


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
