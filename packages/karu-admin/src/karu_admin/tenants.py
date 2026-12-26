"""Models with ``orm.TenantOwned``, of which the panel shows the rows of every tenant.

Only the panel's own statements run inside ``orm.all_tenants()``. The app's rules, titles, form
checks and constructors run outside of it. Its model events are part of saving, so they run as
that does: inside of it for a model that reads rows of tenants and for every deletion, because
that can change the rows of tenants, and outside of it for any other model.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from karu import orm
from karu.i18n import gettext as _
from karu.validation import Custom, Exists, Rule, ValidationContext
from sqlalchemy.exc import NoReferencedTableError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import ColumnProperty, Load, Mapper, RelationshipProperty
from sqlalchemy.sql import visitors

from karu_admin.inheritance import KeysOfParents

__all__ = [
    "AcrossTenants",
    "ExistsForCurrentTenant",
    "InTenant",
    "across",
    "in_tenant",
    "owned_target",
    "reads_tenants",
    "save",
    "tenant_of",
    "why_unchecked",
    "without_tenants",
]

_KEEP_OPTIONS = ("joined", False, "selectin")  # False is another word for "joined"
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


@dataclass(frozen=True, slots=True)
class _Reference:
    """What a column of one record says about another record that has a tenant."""

    target: sa.Column[Any]
    beside: frozenset[sa.Column[Any]]
    """The other columns that are needed to name the record."""


def owned_target(column: Any) -> tuple[type[Any], str] | None:  # noqa: ANN401 - an attribute
    """Return the tenant's model that a column refers to, and the attribute in it.

    It finds models that the panel doesn't show, whose records a form can refer to by their key.
    """
    owned = _owned_tables()
    for reference in _references(column, owned):
        model = owned[reference.target.table]
        return model, sa.inspect(model).get_property_by_column(reference.target).key
    return None


def why_unchecked(model: type[Any], column: Any) -> str | None:  # noqa: ANN401 - an attribute
    """Return why the panel can't keep a reference in the tenant of its record, or None if it can.

    The panel compares one column with a record of the tenant. So it can check a column that names
    the record alone, or with the tenant beside it, which the database compares.
    """
    owned = _owned_tables()
    if not (references := _references(column, owned)):
        return None
    keys = KeysOfParents(_mappers(owned))
    if len({keys.top(reference.target) for reference in references}) > 1:
        return "it refers to several models with a tenant"
    own = sa.inspect(model).columns[tenant_of(model)]
    if not any(reference.beside <= {own} for reference in references):
        return "it is only a part of the key that names a record"
    target = owned[references[0].target.table]
    theirs = sa.inspect(target).columns[tenant_of(target)]
    if _python_type(own) is not _python_type(theirs):
        return "its tenant has a key of another type, so it is another kind of tenant"
    return None


def _references(column: Any, owned: Mapping[Any, type[Any]]) -> list[_Reference]:  # noqa: ANN401
    """Return what a column refers to, by its foreign keys and by the relations of the models.

    A relation can name a column that has no ``ForeignKey``, from any model.
    """
    mine, found = frozenset(column.property.columns), list[_Reference]()
    mappers = _mappers(owned)
    keys = KeysOfParents(mappers)

    def add(own: Any, target: Any, columns: Iterable[Any]) -> None:  # noqa: ANN401 - columns
        for each in _stored(target):
            if each.table in owned and not keys.are_one(own, each):
                found.append(_Reference(each, frozenset(columns) - {own}))

    for own in mine:
        for key in own.foreign_keys:
            try:
                target = key.column
            except NoReferencedTableError:  # the app has no model for that table
                continue
            add(own, target, () if key.constraint is None else key.constraint.columns)
    for relation in (relation for mapper in mappers for relation in mapper.relationships):
        for pairs in (relation.synchronize_pairs, relation.secondary_synchronize_pairs):
            sources = {each for _target, source in pairs or () for each in _stored(source)}
            for target, source in pairs or ():
                for own in _stored(source) & mine:
                    add(own, target, sources)
    return found


def _stored(column: Any) -> frozenset[sa.Column[Any]]:  # noqa: ANN401 - a column of anything
    """Return the columns of tables behind one of an alias or a query. A computed one has none."""
    return frozenset(
        each
        for each in column.base_columns
        if isinstance(each, sa.Column) and isinstance(each.table, sa.Table)
    )


def _mappers(owned: Mapping[Any, type[Any]]) -> set[Mapper[Any]]:
    """Return all models of the app, because any of them can say what a column refers to."""
    registries = {sa.inspect(model).registry for model in owned.values()}
    return {mapper for registry in registries for mapper in registry.mappers}


def _python_type(column: sa.Column[Any]) -> Any:  # noqa: ANN401 - of a value
    kind = column.type
    while isinstance(kind, sa.TypeDecorator):  # it doesn't say what the type below it does
        kind = kind.impl_instance
    try:
        return kind.python_type
    except NotImplementedError:  # a type of the app that doesn't say
        return type(kind)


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
