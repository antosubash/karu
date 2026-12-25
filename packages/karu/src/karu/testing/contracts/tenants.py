"""Reusable contract for models that keep the rows of tenants apart."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any

import sqlalchemy as sa

from karu import orm
from karu.db import DB
from karu.testing.contracts._helpers import require_capability

__all__ = ["contract_tenant_owned"]


async def contract_tenant_owned(
    db: DB,
    make: Callable[[], orm.TenantOwned],
    use_tenant: Callable[[Any], AbstractContextManager[Any]],
    tenants: tuple[Any, Any],
) -> None:
    """Verify that one tenant can't read, change or delete a row of another.

    ``make`` returns a new, valid object of an ``orm.TenantOwned`` model each time, and
    ``use_tenant(key)`` makes one of the two ``tenants`` the current one for a block. The rows
    that this saves stay in the database.
    """
    mine, theirs = tenants
    model: Any = type(make())
    column = model.__tenant_column__
    rows = {}
    for tenant in tenants:
        with use_tenant(tenant):
            async with db.session() as session:
                rows[tenant] = make()
                session.add(rows[tenant])
        require_capability(getattr(rows[tenant], column) == tenant, "a new row gets the tenant")
    foreign = rows[theirs]
    key = sa.inspect(foreign).identity

    with use_tenant(mine):
        async with db.session(read_only=True) as session:
            found = {getattr(row, column) for row in await session.scalars(sa.select(model))}
            require_capability(found == {mine}, f"a query must find only own rows: {found}")
            require_capability(await session.get(model, key) is None, "get() must not find it")
        async with db.session() as session:
            await session.execute(
                sa.delete(model).where(getattr(model, column) == theirs),
                execution_options={"force_delete": True},
            )
        await _require_refused(db, lambda session: session.delete(foreign))
        await _require_refused(db, lambda session: session.execute(sa.insert(model).values()))

    with orm.all_tenants():
        async with db.session(read_only=True) as session:
            left = await session.get(model, key)
            require_capability(left is not None, "another tenant must not delete the row")

    try:
        async with db.session(read_only=True) as session:
            await session.scalars(sa.select(model))
    except orm.TenantError:
        return
    raise AssertionError("a query without a tenant must raise a TenantError")


async def _require_refused(db: DB, change: Callable[[Any], Any]) -> None:
    try:
        async with db.session() as session:
            await change(session)
    except orm.TenantError:
        return
    raise AssertionError("changing the rows of another tenant must raise a TenantError")
