"""Reusable contract for models written with ``karu.orm``."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.orm import DeclarativeBase, Mapped

from karu import orm
from karu.db import DB
from karu.schema import Blueprint, Schema
from karu.testing.contracts._helpers import require_capability

__all__ = ["contract_orm_models"]


class _Base(orm.Model, DeclarativeBase):
    pass


class _Entry(orm.Uuid7Key, orm.SoftDeletes, orm.Timestamps, _Base):
    __tablename__ = "contract_orm"

    label: Mapped[str]


def _entries(t: Blueprint) -> None:
    t.uuid().primary()
    t.string("label", 64)
    t.soft_deletes_tz()
    t.timestamps_tz()


async def contract_orm_models(db: DB) -> None:
    """Verify keys, timestamps and soft deletes on a table made by the schema builder."""
    schema = Schema(db)
    await schema.drop_if_exists("contract_orm")
    await schema.create("contract_orm", _entries)

    entry = _Entry(label="first")
    async with db.session() as session:
        session.add_all([entry, _Entry(label="second")])
    require_capability(entry.created_at == entry.updated_at, "a new row must have one timestamp")
    async with db.session() as session:
        found = await session.get_one(_Entry, entry.id)
        require_capability(found.created_at == entry.created_at, "timestamps must survive storage")
        await session.delete(found)

    labels = sa.select(_Entry.label).order_by(_Entry.label)
    async with db.session(read_only=True) as session:
        left = (await session.scalars(labels)).all()
        require_capability(left == ["second"], f"a deleted row must be hidden: {left}")
        trashed = labels.execution_options(with_trashed=True)
        everything = (await session.scalars(trashed)).all()
        require_capability(everything == ["first", "second"], f"with_trashed: {everything}")
    async with db.session() as session:
        await orm.force_delete(session, entry)
    count = await db.table("contract_orm").count()
    require_capability(count == 1, f"force_delete must remove the row, found {count}")
