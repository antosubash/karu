"""Regression tests for model/factory/typing/DB-builder/view friction fixes."""

from __future__ import annotations

import dataclasses
import importlib
import os
import sys
import textwrap
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, assert_type

import pytest

from karu import App, Options, current_app, model, require_app, task
from karu._internal.errors import ScopeError
from karu._internal.json import SecretStr
from karu.config import read_testing_env
from karu.config.models import DatabaseConfig
from karu.db import DB, JSON, open_db
from karu.factory import Factory
from karu.head.head import Head
from karu.testing import TestClient
from karu.testing.contracts._model_schema import (
    Author,
    Comment,
    Post,
    create_contract_schema,
)
from karu.view._head_global import HeadGlobal


def _sqlite() -> DB:
    return open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))


# --- 1. create() with Mapping fills dataclass defaults ------------------------------------------


@model.dataclass(kw_only=True, slots=True, table="fx_renders")
class Render(model.Model):
    id: Annotated[int | None, model.pk()] = None
    name: str
    status: str = "queued"
    note: str = dataclasses.field(default_factory=lambda: "n/a")
    tries: int = 3


async def test_create_mapping_applies_dataclass_defaults() -> None:
    db = _sqlite()
    await db.exec(
        "CREATE TABLE fx_renders (id INTEGER PRIMARY KEY, name TEXT NOT NULL, "
        "status TEXT NOT NULL, note TEXT NOT NULL, tries INTEGER NOT NULL)"
    )
    try:
        row = await model.create(Render, {"name": "a"}, db=db)
        assert row.status == "queued"
        assert row.tries == 3 and row.note == "n/a"
        row2 = await model.create(Render, {"name": "b", "status": "done"}, db=db)
        assert row2.status == "done"
        n = await model.insert_many(Render, [{"name": "c"}, {"name": "d"}], db=db)
        assert n == 2
    finally:
        await db.close()


# --- 2. TYPE_CHECKING relation targets ----------------------------------------------------------


async def test_relation_target_imported_only_under_type_checking(tmp_path: Path) -> None:
    pkg = tmp_path / "fx_tc_pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "scene.py").write_text(
        textwrap.dedent(
            """
            from __future__ import annotations
            from typing import TYPE_CHECKING, Annotated
            from karu import model

            if TYPE_CHECKING:
                from fx_tc_pkg.shot import Shot


            @model.dataclass(kw_only=True, slots=True, table="fx_scenes")
            class Scene(model.Model):
                id: Annotated[int | None, model.pk()] = None
                name: str
                shots: Annotated[list[Shot] | None, model.HasMany(foreign_key="scene_id")] = None
            """
        )
    )
    (pkg / "shot.py").write_text(
        textwrap.dedent(
            """
            from __future__ import annotations
            from typing import Annotated
            from karu import model


            @model.dataclass(kw_only=True, slots=True, table="fx_shots")
            class Shot(model.Model):
                id: Annotated[int | None, model.pk()] = None
                scene_id: int
                label: str
            """
        )
    )
    sys.path.insert(0, str(tmp_path))
    try:
        scene_mod = importlib.import_module("fx_tc_pkg.scene")
        shot_mod = importlib.import_module("fx_tc_pkg.shot")
        db = _sqlite()
        await db.exec("CREATE TABLE fx_scenes (id INTEGER PRIMARY KEY, name TEXT NOT NULL)")
        await db.exec(
            "CREATE TABLE fx_shots (id INTEGER PRIMARY KEY, scene_id INT NOT NULL, label TEXT)"
        )
        scene = await model.create(scene_mod.Scene, {"name": "s"}, db=db)
        await model.create(shot_mod.Shot, {"scene_id": scene.id, "label": "x"}, db=db)
        loaded = await model.query(scene_mod.Scene, db=db).with_("shots").first()
        assert loaded is not None and [s.label for s in loaded.shots] == ["x"]
        await db.close()
    finally:
        sys.path.remove(str(tmp_path))
        for name in [m for m in sys.modules if m.startswith("fx_tc_pkg")]:
            del sys.modules[name]


async def test_unresolvable_relation_target_error_is_clear(tmp_path: Path) -> None:
    pkg = tmp_path / "fx_bad_pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "m.py").write_text(
        textwrap.dedent(
            """
            from __future__ import annotations
            from typing import TYPE_CHECKING, Annotated
            from karu import model

            if TYPE_CHECKING:
                from nowhere import Ghost


            @model.dataclass(kw_only=True, slots=True, table="fx_bad")
            class Bad(model.Model):
                id: Annotated[int | None, model.pk()] = None
                ghosts: Annotated[list[Ghost] | None, model.HasMany(foreign_key="bad_id")] = None
            """
        )
    )
    sys.path.insert(0, str(tmp_path))
    try:
        mod = importlib.import_module("fx_bad_pkg.m")
        db = _sqlite()
        await db.exec("CREATE TABLE fx_bad (id INTEGER PRIMARY KEY)")
        await model.create(mod.Bad, {}, db=db)
        with pytest.raises(ValueError, match="TYPE_CHECKING"):
            await model.query(mod.Bad, db=db).with_("ghosts").get()
        await db.close()
    finally:
        sys.path.remove(str(tmp_path))
        for name in [m for m in sys.modules if m.startswith("fx_bad_pkg")]:
            del sys.modules[name]


# --- 3. Factory chain methods return Self -------------------------------------------------------


class _RenderFactory(Factory[Render]):
    model = Render

    def definition(self, fake: object) -> dict[str, object]:
        return {"name": "r"}

    def finished(self) -> _RenderFactory:
        return self.state({"status": "done"})


def test_factory_chain_returns_subclass() -> None:
    f = _RenderFactory().count(2).state({"tries": 1}).sequence({"name": "a"}).with_seed(1)
    assert_type(f, _RenderFactory)
    assert isinstance(f, _RenderFactory)
    assert isinstance(f.unique("name").finished(), _RenderFactory)


# --- 4. task.* typing ---------------------------------------------------------------------------


async def _async_int() -> int:
    return 1


def _sync_str() -> str:
    return "a"


async def test_task_helpers_infer_awaited_types() -> None:
    a, b = await task.both(_async_int, _sync_str)
    assert_type(a, int)
    assert_type(b, str)
    c, d = await task.both(_async_int, _async_int)
    assert_type(c, int)
    assert (a, b, c, d) == (1, "a", 1, 1)
    out = await task.map([1, 2], lambda x: _async_int())
    assert_type(out, list[int])
    win = await task.first(_async_int, _async_int)
    assert_type(win, int)
    assert await task.timeout(1, _async_int) == 1


# --- 5. require_app -----------------------------------------------------------------------------


async def test_require_app_is_typed_and_scoped() -> None:
    assert current_app() is None
    with pytest.raises(ScopeError):
        require_app()
    async with TestClient(App(Options(env=read_testing_env()))) as client, client.scope():
        app = require_app()
        assert_type(app, App)
        assert app is client.app


# --- 6. SQLite temporal normalisation -----------------------------------------------------------


async def test_sqlite_builder_rows_return_datetimes() -> None:
    db = _sqlite()
    await db.exec(
        "CREATE TABLE fx_ev (id INTEGER PRIMARY KEY, ends_at DATETIME, day DATE, note TEXT)"
    )
    try:
        t = datetime(2026, 1, 2, 3, 4, 5)
        await db.table("fx_ev").insert(
            {"id": 1, "ends_at": t, "day": date(2026, 1, 2), "note": "n"}
        )
        row = await db.table("fx_ev").first()
        assert row["ends_at"] == t and isinstance(row["day"], date)
        assert not isinstance(row["day"], datetime)
        assert row["note"] == "n"
        selected = await db.table("fx_ev").select("ends_at").get()
        assert selected[0]["ends_at"] == t
        raw = await db.select("SELECT ends_at FROM fx_ev")
        assert isinstance(raw[0]["ends_at"], str)  # raw SQL is documented as unconverted
    finally:
        await db.close()


# --- 7. rowcount for multi-row Postgres upsert --------------------------------------------------


async def test_postgres_multirow_upsert_rowcount() -> None:
    url = os.environ.get("KARU_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("KARU_TEST_POSTGRES_URL not set")
    db = open_db(DatabaseConfig(url=SecretStr(url)))
    try:
        await db.exec("DROP TABLE IF EXISTS fx_rc")
        await db.exec("CREATE TABLE fx_rc (uid text primary key, v int)")
        await db.table("fx_rc").insert({"uid": "a", "v": 1})
        rows = [{"uid": u, "v": 2} for u in "abc"]
        res = await db.table("fx_rc").upsert(rows, ["uid"], [])
        assert res.rowcount == 2 and res.rows == ()
        res = await db.table("fx_rc").upsert(rows, ["uid"], ["v"])
        assert res.rowcount == 3
        res = await db.table("fx_rc").upsert(rows, ["uid"], [], returning=["uid"])
        assert res.rowcount == 0 and res.rows == ()
        res = await db.table("fx_rc").insert_many([{"uid": "x", "v": 1}, {"uid": "y", "v": 1}])
        assert res.rowcount == 2
    finally:
        await db.exec("DROP TABLE IF EXISTS fx_rc")
        await db.close()


# --- 8. morph aliases with db= and no scope -----------------------------------------------------


async def test_morph_alias_resolves_with_db_outside_scope() -> None:
    opts = Options(env=read_testing_env(), morphs={"post": Post})
    async with TestClient(App(opts)) as client:
        db = client.app.db
        await create_contract_schema(db)
        a = await model.create(Author, {"name": "Ada"}, db=db)
        post = await model.create(Post, {"author_id": a.id, "title": "T"}, db=db)
        c = await model.create_related(post, Comment, {"body": "b"}, relation="comments", db=db)
        assert c.commentable_type == "post"
        got = await model.query(Comment, db=db).with_("commentable").first()
        assert got is not None and got.commentable.title == "T"


# --- 9. raw dict writes -------------------------------------------------------------------------


async def test_builder_dict_value_raises_clear_error() -> None:
    db = _sqlite()
    await db.exec("CREATE TABLE fx_j (id INTEGER PRIMARY KEY, data TEXT)")
    try:
        with pytest.raises(TypeError, match=r"JSON"):
            await db.table("fx_j").insert({"id": 1, "data": {"a": 1}})
        await db.table("fx_j").insert({"id": 1, "data": JSON({"a": 1})})
        assert (await db.table("fx_j").first())["data"] is not None
    finally:
        await db.close()


# --- 10. `head` template global -----------------------------------------------------------------


def test_head_global_usable_without_context(tmp_path: Path) -> None:
    from karu.view.engine import ViewEngine

    (tmp_path / "p.html").write_text("{% if head %}[{{ head.render() }}]{% endif %}")
    (tmp_path / "q.html").write_text("{{ head().render() }}")
    engine = ViewEngine(tmp_path, app_env="testing", debug=False)
    engine.register_function("head", HeadGlobal(lambda: Head()))
    assert engine.render("p", {}).startswith("[")  # no 500: the global acts as a default Head
    assert isinstance(engine.render("q", {}), str)  # head() still returns a fresh Head
    assert "Mine" in engine.render("p", {"head": Head().title("Mine")})  # context wins
