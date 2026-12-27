"""The database guide's section on two requests at once: its code does what the text says."""

from __future__ import annotations

import asyncio
import re
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from jinja2 import Environment
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

import karu
from karu import Options, db, orm
from karu.schema import Blueprint, Schema
from karu.testing import TestClient, require_postgres
from karu.validation import ValidationError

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


def _guide_blocks() -> list[str]:
    section = GUIDE.read_text(encoding="utf-8").split("## Two Requests at Once", 1)[1]
    return re.findall(r"^```python\n(.*?)^```$", section, re.MULTILINE | re.DOTALL)


def _guide_functions(monkeypatch: pytest.MonkeyPatch) -> dict[str, Callable[..., Awaitable[bool]]]:
    blocks = _guide_blocks()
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


async def test_an_edit_of_an_older_version_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model, handler = _guide_blocks()[3:5]
    models = ModuleType("app.models")
    monkeypatch.setitem(sys.modules, "app.models", models)
    vars(models)["Base"] = _Base
    exec(model.replace('"visits"', '"race_visits"'), vars(models))  # noqa: S102 - our own guide
    found: dict[str, Any] = {"__name__": "guide"}
    exec(handler, found)  # noqa: S102 - our own guide
    visit_model, edit, update = models.Visit, found["EditVisit"], found["update_visit"]

    def define(t: Blueprint) -> None:
        t.uuid("id").primary()
        t.text("notes")
        t.integer("version").default(1)

    env = {"DB_URL": f"sqlite+aiosqlite:///{tmp_path}/visits.db"}
    async with TestClient(Options(), env=env) as client, client.scope():
        await Schema(client.app.db).create("race_visits", define)
        async with db.session() as session:
            visit = visit_model(notes="as planned")
            session.add(visit)
        await update(visit.id, edit(notes="from the office", version=1))
        with pytest.raises(ValidationError) as refused:
            await update(visit.id, edit(notes="typed offline", version=1))
        assert list(refused.value.errors) == ["version"]
        assert refused.value.old_input == {"notes": "typed offline", "version": 1}
        await update(visit.id, edit(notes="both", version=2))
        async with db.session(read_only=True) as session:
            saved = await session.get_one(visit_model, visit.id)
            assert (saved.notes, saved.version) == ("both", 3)


@pytest.mark.parametrize(("wrong", "sent"), [("notes", "1"), ("version", "2")])
def test_the_form_takes_a_new_version_only_after_saying_so(wrong: str, sent: str) -> None:
    section = GUIDE.read_text(encoding="utf-8").split("## Two Requests at Once", 1)[1]
    [template] = re.findall(r"^```html\n(.*?)^```$", section, re.MULTILINE | re.DOTALL)
    page = Environment(autoescape=True).from_string(template)
    shown = page.render(
        visit={"version": 2, "notes": "from the office"},
        error={wrong: "No."}.get,
        old={"version": "1"}.get,
    )
    assert f'value="{sent}"' in shown
    assert ("from the office" in shown) == (wrong == "version")
