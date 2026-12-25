"""Models with ``orm.TenantOwned``, of which the panel shows the rows of every tenant.

Only the panel's own statements run inside ``orm.all_tenants()``. The app's rules, titles, form
checks and constructors run outside of it. Its model events can't: they are part of saving.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from karu import orm
from karu.i18n import gettext as _
from karu.validation import Exists, Rule, ValidationContext
from sqlalchemy.exc import NoReferencedTableError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapper
from sqlalchemy.sql import visitors

__all__ = [
    "AcrossTenants",
    "ExistsForCurrentTenant",
    "InTenant",
    "across",
    "deletes_of_tenants",
    "in_tenant",
    "is_same_kind",
    "owned_target",
    "reads_tenants",
    "save",
    "tenant_of",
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
    return any(
        part in owned
        for attr in mapper.column_attrs
        if not isinstance(attr.expression, sa.Column)  # a column_property() can hold a query
        for part in visitors.iterate(attr.expression)
        if isinstance(part, sa.Table)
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

    They do unless their keys refer to different tables.
    """
    mine, theirs = _tenants_table(one), _tenants_table(other)
    return not mine or not theirs or not mine.isdisjoint(theirs)


def _tenants_table(model: type[Any]) -> set[str]:
    column: Any = sa.inspect(model).columns[tenant_of(model)]
    if column.foreign_keys:
        return {key.target_fullname for key in column.foreign_keys}
    # A company can be a row of its own.
    return {f"{column.table.fullname}.{column.name}"} if column.primary_key else set()


def deletes_of_tenants(session: AsyncSession) -> bool:
    """Return whether the deletions of a session read or change rows of tenants."""
    models = {type(record) for record in session.deleted}
    return any(
        issubclass(part, orm.TenantOwned)
        for model in models
        for part in (model, *(r.mapper.class_ for r in sa.inspect(model).relationships))
    )


async def save(session: AsyncSession, *, of_tenants: bool) -> None:
    """Send all changes now, so that nothing is left for the end of the transaction.

    The app's model events run here. They can change more records, which are sent too.
    """
    with across(of_tenants):
        for _attempt in range(_MOST_FLUSHES):
            if not (session.new or session.dirty or session.deleted):
                return
            await session.flush()


@dataclass(frozen=True, slots=True)
class InTenant:
    """A rule that has to know the tenant of the record. Make one with ``in_tenant()``."""

    build: Callable[[Any], Rule]

    def check(self, value: Any, ctx: ValidationContext) -> Any:  # noqa: ANN401 - as a rule's
        """Refuse to run without the panel, which says what the tenant is."""
        del value, ctx
        raise RuntimeError("in_tenant() only works in Resource(rules=...) of a tenant's model.")


def in_tenant(build: Callable[[Any], Rule]) -> InTenant:
    """Check a field with a rule that is made for the tenant of the record::

        field("number", in_tenant(lambda key: Unique(Invoice, where={"company_id": key})))

    The rule sees the rows of every tenant, so ``where=`` has to name the one.
    """
    return InTenant(build)


@dataclass(frozen=True, slots=True)
class AcrossTenants:
    """Lets a rule see the rows of every tenant."""

    rule: Rule

    async def check(self, value: Any, ctx: ValidationContext) -> Any:  # noqa: ANN401 - as a rule's
        with orm.all_tenants():
            result = self.rule.check(value, ctx)
            return await result if inspect.isawaitable(result) else result


class ExistsForCurrentTenant(Exists):
    """For someone who may not see the records of every tenant, so they learn nothing of them."""

    async def check(self, value: Any, ctx: ValidationContext) -> str | None:  # noqa: ANN401
        try:
            return await super().check(value, ctx)
        except orm.TenantError:
            return _("One of these values refers to a record that doesn't exist.")
