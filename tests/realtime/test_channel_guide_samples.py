"""The channels in the guide and the skill only let in the users their records belong to."""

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
from karu.schema import Blueprint, Schema
from karu.testing import TestClient

pytestmark = pytest.mark.docs

_KARU = Path(karu.__file__).parent
_SKILLS = _KARU / "_starter_template" / ".agents" / "skills"
_PAGES = {
    "guide": _KARU / "docs" / "realtime.md",
    "skill": _SKILLS / "realtime-and-broadcasting" / "SKILL.md",
}


class _Base(orm.Model, DeclarativeBase):
    pass


class User(_Base):
    __tablename__ = "channel_users"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(default="Ann")


class Order(_Base):
    __tablename__ = "channel_orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]


class RoomMember(_Base):
    __tablename__ = "channel_room_members"

    room_id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(primary_key=True)


def _orders(t: Blueprint) -> None:
    t.id()
    t.integer("user_id")


def _members(t: Blueprint) -> None:
    t.integer("room_id")
    t.integer("user_id")
    t.primary(["room_id", "user_id"])


@pytest.mark.parametrize("page", _PAGES)
async def test_the_sample_channels_check_the_record(
    page: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = _PAGES[page].read_text(encoding="utf-8")
    blocks = re.findall(r"^```python\n(.*?)^```$", text, re.MULTILINE | re.DOTALL)
    models = ModuleType("app.models")
    vars(models).update(Order=Order, RoomMember=RoomMember)
    monkeypatch.setitem(sys.modules, "app.models", models)
    sample: dict[str, Any] = {}
    exec(next(b for b in blocks if "private-orders.{id}" in b), sample)  # noqa: S102 - our own guide

    async with (
        TestClient(Options(), env={"DB_URL": f"sqlite+aiosqlite:///{tmp_path}/c.db"}) as client,
        client.scope(),
    ):
        schema = Schema(client.app.db)
        await schema.create("channel_orders", _orders)
        await schema.create("channel_room_members", _members)
        async with db.session() as session:
            session.add(Order(id=2, user_id=1))
            session.add(RoomMember(room_id=5, user_id=1))

        channels = client.app.reverb
        sample["register"](_Channels(channels))
        with auth.with_user(User(id=1)):
            assert await channels.can_subscribe("private-orders.2", None) is True
            assert await channels.can_subscribe("presence-room.5", None) == {
                "id": 1,
                "info": {"name": "Ann"},
            }
            assert not await channels.can_subscribe("private-orders.x", None)
        with auth.with_user(User(id=2)):
            assert not await channels.can_subscribe("private-orders.2", None)
            assert not await channels.can_subscribe("presence-room.5", None)
        assert not await channels.can_subscribe("private-orders.2", None)


class _Channels:
    """The part of a ``Registrar`` that the sample uses."""

    def __init__(self, hub: Any) -> None:
        self.channel = hub.authorize
