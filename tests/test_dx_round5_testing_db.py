"""Round-5 DX fixes: RefreshDatabase binds a scope (feedwatch#12) and fresh=True (clinic#9)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import pytest

from karu import model
from karu._internal.scope import current_unit
from karu.migrate import Migration
from karu.options import Options
from karu.schema import Schema
from karu.testing import TestClient


@model.dataclass(table="r5_notes")
class R5Note(model.Model):
    id: Annotated[int | None, model.pk()] = None
    title: str = ""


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
            await model.create(R5Note, {"title": "a"})
            assert await model.query(R5Note).count() == 1
            (await client.get("/up")).assert_ok()
        assert current_unit() is None
        async with client.refresh_database():
            assert await model.query(R5Note).count() == 0  # rolled back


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
            await model.create(R5Note, {"title": "seed"})

    async with TestClient(opts, env={"DB_URL": url}) as client, client.refresh_database():
        assert await model.query(R5Note).count() == 1  # default: data is kept

    async with TestClient(opts, env={"DB_URL": url}) as client:
        async with client.refresh_database(fresh=True):
            assert await model.query(R5Note).count() == 0
            await model.create(R5Note, {"title": "in-test"})
        async with client.refresh_database(fresh=True):  # once per DB: no second wipe
            assert await model.query(R5Note).count() == 0


async def test_refresh_database_fresh_refuses_production() -> None:
    opts = Options(migrations=(_migration(),))
    async with TestClient(opts, env={"APP_ENV": "production"}) as client:
        with pytest.raises(RuntimeError, match="production"):
            async with client.refresh_database(fresh=True):
                pass
