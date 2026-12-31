"""Field-level ORM audit log browser in the admin panel."""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

from admin_app import Browser, app_options, signed_in
from karu import AuditConfig, db, orm
from karu.audit import MemoryAuditStore, audit_migration
from karu.migrate import Migration
from karu.schema import Blueprint, Schema
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu_admin import AdminPackage, anyone
from karu_admin.rules import no_one

PAGE = "/admin/audit"


class _Base(orm.Model, DeclarativeBase):
    pass


class _AuditedItem(orm.Auditable, _Base):
    __tablename__ = "admin_audit_items"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]


async def _create_items(schema: Schema) -> None:
    def _bp(bp: Blueprint) -> None:
        bp.id()
        bp.string("name", 120)

    await schema.create("admin_audit_items", _bp)


_ITEMS_MIGRATION = Migration(name="0001_admin_audit_items", up=_create_items)


@asynccontextmanager
async def _open(
    *,
    audit_enabled: bool = True,
    can_operate: Any = anyone,
    url: str = "sqlite+aiosqlite:///:memory:",
) -> AsyncGenerator[Browser]:
    panel = AdminPackage(can_enter=anyone, can_operate=can_operate)
    options = app_options(panel, audit_migration(), _ITEMS_MIGRATION, DB_URL=url)
    if audit_enabled:
        options = dataclasses.replace(
            options,
            audit=AuditConfig(mode="opt_in"),
            audit_store=MemoryAuditStore(),
        )
    async with signed_in(options) as client:
        yield client


async def test_audit_page_shows_and_filters_entries() -> None:
    async with _open(audit_enabled=True) as client:
        (await client.get("/admin")).assert_see(f'href="{PAGE}"')

        async with client.app.scope():
            async with db.session() as session:
                item = _AuditedItem(name="Before")
                session.add(item)
            async with db.session() as session:
                loaded = await session.get_one(_AuditedItem, item.id)
                loaded.name = "After"

        page = (await client.get(PAGE)).assert_ok()
        page.assert_see("_AuditedItem").assert_see("Before").assert_see("After")

        # Filter by action=update
        filtered = (await client.get(f"{PAGE}?action=update")).assert_ok()
        filtered.assert_see("Updated").assert_see("Before").assert_see("After")

        # Filter by non-matching entity_type
        empty = (await client.get(f"{PAGE}?entity_type=NoSuchModel")).assert_ok()
        empty.assert_see("No audit entries found.")


async def test_audit_page_hidden_when_disabled_and_requires_operator() -> None:
    async with _open(audit_enabled=False) as client:
        (await client.get("/admin")).assert_dont_see(f'href="{PAGE}"')
        (await client.get(PAGE)).assert_ok().assert_see(
            "Audit logging is not enabled for this application."
        )

    async with _open(audit_enabled=True, can_operate=no_one) as client:
        (await client.get(PAGE)).assert_forbidden()
