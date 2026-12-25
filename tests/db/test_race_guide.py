"""The database guide's section on two requests at once: its code does what the text says."""

from __future__ import annotations

import asyncio
import re
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import ModuleType

import pytest
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

import karu
from karu import Options, db, orm
from karu.schema import Blueprint, Schema
from karu.testing import TestClient, require_postgres

pytestmark = pytest.mark.docs

GUIDE = Path(karu.__file__).parent / "docs" / "database-and-migrations.md"


class _Base(orm.Model, DeclarativeBase):
    pass


class Product(_Base):
    __tablename__ = "race_products"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    stock: Mapped[int]


def _define(t: Blueprint) -> None:
    t.id()
    t.integer("stock")


def _guide_functions(monkeypatch: pytest.MonkeyPatch) -> dict[str, Callable[..., Awaitable[bool]]]:
    section = GUIDE.read_text(encoding="utf-8").split("## Two Requests at Once", 1)[1]
    blocks = re.findall(r"^```python\n(.*?)^```$", section, re.MULTILINE | re.DOTALL)
    models = ModuleType("app.models")
    vars(models)["Product"] = Product
    monkeypatch.setitem(sys.modules, "app.models", models)
    found: dict[str, Callable[..., Awaitable[bool]]] = {}
    for code in blocks[1:3]:
        exec(code.replace('"products"', '"race_products"'), found)  # noqa: S102 - our own guide
    return found


@pytest.mark.parametrize("driver", ["sqlite", "postgres"])
async def test_the_last_item_is_sold_once(
    driver: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = require_postgres() if driver == "postgres" else f"sqlite+aiosqlite:///{tmp_path}/race.db"
    functions = _guide_functions(monkeypatch)
    async with TestClient(Options(), env={"DB_URL": url}) as client:
        schema = Schema(client.app.db)
        await schema.drop_if_exists("race_products")
        await schema.create("race_products", _define)
        for take in (functions["take_one"], lambda i: functions["take"](i, 1)):
            async with client.scope(), db.session() as session:
                product = Product(stock=1)
                session.add(product)

            async def attempt() -> bool:
                async with client.scope():
                    return await take(product.id)  # noqa: B023 - awaited in this iteration

            assert sorted(await asyncio.gather(attempt(), attempt())) == [False, True]
        await schema.drop_if_exists("race_products")
