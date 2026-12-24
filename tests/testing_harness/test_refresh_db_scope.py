"""Round-5 DX fixes: RefreshDatabase binds a scope (feedwatch#12) and fresh=True (clinic#9)."""

from __future__ import annotations

from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu import db, orm
from karu._internal.scope import current_unit
from karu.migrate import Migration
from karu.options import Options
from karu.schema import Schema
from karu.testing import TestClient


class _Base(orm.Model, DeclarativeBase):
    pass


class R5Note(_Base):
    __tablename__ = "r5_notes"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    title: Mapped[str] = mapped_column(default="")


async def _add(title: str) -> None:
    async with db.session() as s:
        s.add(R5Note(title=title))


async def _count() -> int:
    async with db.session(read_only=True) as s:
        return await s.scalar(sa.select(sa.func.count()).select_from(R5Note)) or 0


def _migration() -> Migration:
    async def up(schema: Schema) -> None:
        await schema.create("r5_notes", lambda t: (t.id(), t.string("title", 100)))

    return Migration(name="m001_r5_notes", up=up)


async def test_refresh_database_binds_a_scope_for_model_calls() -> None:
    async with TestClient(Options(migrations=(_migration(),))) as client:
        assert current_unit() is None
        async with client.refresh_database():
            unit = current_unit()
            assert unit is not None and unit.app is client.app
            await _add("a")
            assert await _count() == 1
            (await client.get("/up")).assert_ok()
        assert current_unit() is None
        async with client.refresh_database():
            assert await _count() == 0  # rolled back


async def test_refresh_database_scope_can_be_disabled() -> None:
    async with (
        TestClient(Options(migrations=(_migration(),))) as client,
        client.refresh_database(scope=False),
    ):
        assert current_unit() is None


async def test_refresh_database_reuses_an_outer_scope() -> None:
    async with (
        TestClient(Options(migrations=(_migration(),))) as client,
        client.scope() as outer,
        client.refresh_database(),
    ):
        assert current_unit() is outer


async def test_refresh_database_fresh_wipes_leftover_data_once(tmp_path: Path) -> None:
    url = f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    opts = Options(migrations=(_migration(),))
    # A "dev" run leaves committed rows behind.
    async with TestClient(opts, env={"DB_URL": url}) as client:
        await client.app.migrator().run()
        async with client.scope():
            await _add("seed")

    async with TestClient(opts, env={"DB_URL": url}) as client, client.refresh_database():
        assert await _count() == 1  # default: data is kept

    async with TestClient(opts, env={"DB_URL": url}) as client:
        async with client.refresh_database(fresh=True):
            assert await _count() == 0
            await _add("in-test")
        async with client.refresh_database(fresh=True):  # once per DB: no second wipe
            assert await _count() == 0


async def test_refresh_database_fresh_refuses_production() -> None:
    opts = Options(migrations=(_migration(),))
    async with TestClient(opts, env={"APP_ENV": "production"}) as client:
        with pytest.raises(RuntimeError, match="production"):
            async with client.refresh_database(fresh=True):
                pass
