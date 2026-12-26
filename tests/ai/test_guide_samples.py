"""The sample agent in the guide and the skill only shows a user their own orders."""

from __future__ import annotations

import re
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

import karu
from karu import Options, auth, db, orm
from karu.errors import UnauthorizedError
from karu.schema import Blueprint, Schema
from karu.testing import TestClient

pytestmark = pytest.mark.docs

_KARU = Path(karu.__file__).parent
_PAGES = {
    "guide": _KARU / "docs" / "ai.md",
    "skill": _KARU / "_starter_template" / ".agents" / "skills" / "ai-agents" / "SKILL.md",
}


class _Base(orm.Model, DeclarativeBase):
    pass


class User(_Base):
    __tablename__ = "guide_users"

    id: Mapped[int] = mapped_column(primary_key=True)


class Order(_Base):
    __tablename__ = "guide_orders"

    number: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    status: Mapped[str]


def _define(t: Blueprint) -> None:
    t.integer("number").primary()
    t.integer("user_id")
    t.string("status")


@pytest.mark.parametrize("page", _PAGES)
async def test_the_sample_tool_only_finds_orders_of_the_signed_in_user(
    page: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = _PAGES[page].read_text(encoding="utf-8")
    blocks = re.findall(r"^```python\n(.*?)^```$", text, re.MULTILINE | re.DOTALL)
    models = ModuleType("app.models")
    vars(models).update(Order=Order, User=User)
    monkeypatch.setitem(sys.modules, "app.models", models)
    sample: dict[str, Any] = {}
    exec(next(b for b in blocks if "def order_status" in b), sample)  # noqa: S102 - our own guide
    order_status = sample["order_status"]

    async with (
        TestClient(Options(), env={"DB_URL": f"sqlite+aiosqlite:///{tmp_path}/a.db"}) as client,
        client.scope(),
    ):
        await Schema(client.app.db).create("guide_orders", _define)
        async with db.session() as session:
            session.add(Order(number=7, user_id=1, status="shipped"))

        with auth.with_user(User(id=1)):
            assert await order_status(7) == "shipped"
        with auth.with_user(User(id=2)):
            assert await order_status(7) == "unknown order"
        with pytest.raises(UnauthorizedError):
            await order_status(7)
