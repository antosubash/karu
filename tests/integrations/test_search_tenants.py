"""Search indexes are kept from the rows of every tenant, whoever is the current one."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextvars import ContextVar
from typing import Any, ClassVar

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from karu import App, Options, orm
from karu.config.env import read_testing_env
from karu.migrate import Migration
from karu.queue import MemoryDriver, Worker
from karu.schema import Schema
from karu.search import MemorySearchEngine
from karu.testing import CommandTester

_shop: ContextVar[str | None] = ContextVar("shop", default=None)


class Base(orm.Model, DeclarativeBase):
    pass


class Brand(Base):
    """Shared by the products of all shops."""

    __tablename__ = "shared_brands"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]


class Product(orm.TenantOwned, Base):
    __tablename__ = "shop_products"
    __tenant_column__ = "shop"
    __search_relations__: ClassVar = ("brand",)

    id: Mapped[int] = mapped_column(primary_key=True)
    shop: Mapped[str] = mapped_column(init=False)
    brand_id: Mapped[int] = mapped_column(sa.ForeignKey("shared_brands.id"), default=1)
    brand: Mapped[Brand] = relationship(init=False)

    @classmethod
    def current_tenant(cls) -> str:
        if (shop := _shop.get()) is None:
            raise orm.TenantError("No shop was chosen.")
        return shop

    @classmethod
    def searchable_as(cls) -> str:
        return "products"

    def search_key(self) -> str:
        return str(self.id)

    def to_searchable_array(self) -> dict[str, Any]:
        return {"shop": self.shop, "brand": self.brand.name}


async def _create_tables(schema: Schema) -> None:
    await schema.create("shared_brands", lambda t: (t.id(), t.string("name")))
    await schema.create(
        "shop_products", lambda t: (t.id(), t.string("shop"), t.big_integer("brand_id"))
    )


@pytest.fixture(params=["", "search"], ids=["direct", "queued"])
async def app(request: pytest.FixtureRequest) -> AsyncIterator[App]:
    env = {
        "DB_URL": "sqlite+aiosqlite:///:memory:",
        "QUEUE_DRIVER": "memory",
        "SEARCH_QUEUE": request.param,
    }
    app = App(
        Options(
            env=read_testing_env(env),
            searchable_models=(Product,),
            migrations=(Migration("0001_create_products", up=_create_tables),),
            search_engine=MemorySearchEngine(),
            queue_connections={"memory": MemoryDriver()},
        )
    )
    try:
        async with app.scope():
            await app.migrator().run()
            async with app.db.session() as session:
                session.add(Brand(id=1, name="Acme"))
            for number, shop in enumerate(("north", "south"), 1):
                token = _shop.set(shop)
                async with app.db.session() as session:
                    session.add(Product(id=number))
                _shop.reset(token)
            yield app
    finally:
        await app.close()


async def _indexed(app: App) -> list[tuple[str, str]]:
    if app.config.search.queue:
        await Worker(app.queue, queues=("search",), stop_when_empty=True, log_jobs=False).run()
    hits = (await app.search.search(Product, limit=100)).hits
    return sorted((hit.document["shop"], hit.document["brand"]) for hit in hits)


async def test_saving_a_shared_record_indexes_the_rows_of_every_tenant(app: App) -> None:
    assert await _indexed(app) == [("north", "Acme"), ("south", "Acme")]
    async with app.db.session() as session:  # no shop is chosen here
        (await session.get_one(Brand, 1)).name = "Zenith"
    assert await _indexed(app) == [("north", "Zenith"), ("south", "Zenith")]


async def test_search_import_reads_the_rows_of_every_tenant(app: App) -> None:
    await _indexed(app)
    await app.search.flush("products")
    (await CommandTester(app).run("search:import")).assert_success()
    assert await _indexed(app) == [("north", "Acme"), ("south", "Acme")]
