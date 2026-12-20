"""Model, validation, queue, storage, console, and fs regression tests."""

from __future__ import annotations

import io
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated as TypingAnnotated
from typing import Any

import pytest
from rich.console import Console as RichConsole

from karu import App, Options, model
from karu._internal.fs import atomic_write, read_nofollow
from karu.config.env import read_testing_env
from karu.console.command import ConsoleContext
from karu.migrate import Migration
from karu.model import Column, HasOneOfMany
from karu.model import HasMany as Children
from karu.queue import DatabaseDriver, MemoryDriver, QueueManager, create_queue_tables, job
from karu.queue._make_job import camel_to_snake, render_job_source, scaffold_job_file
from karu.schema import Schema
from karu.storage.path_safety import filter_listed_keys
from karu.validation import FieldRule, Sometimes, ValidationError, validate


def test_model_unresolved_ordinary_and_misleading_column_raise() -> None:
    class _BadModel(model.Model):
        id: TypingAnnotated[int | None, Column(primary_key=True)] = None
        amount: Any = 0

    _BadModel.__annotations__["amount"] = "NoSuchFieldType"
    with pytest.raises(NameError, match="NoSuchFieldType"):
        model.dataclass(kw_only=True, slots=True, table="bad_models_r2")(_BadModel)

    class _MisleadingCol(model.Model):
        id: TypingAnnotated[int | None, Column(primary_key=True)] = None
        amount: Any = 0

    _MisleadingCol.__annotations__["amount"] = 'TypingAnnotated[NoSuchType, Column(name="HasMany")]'
    with pytest.raises(NameError, match="NoSuchType"):
        model.dataclass(kw_only=True, slots=True, table="misleading_r2")(_MisleadingCol)


@model.dataclass(kw_only=True, slots=True, table="aliased_parents_r2")
class _AliasedParent(model.Model):
    id: TypingAnnotated[int | None, Column(primary_key=True)] = None
    children: TypingAnnotated[list[_AliasedChild], Children(lambda: _AliasedChild)] = field(
        default_factory=list, init=False, repr=False
    )


@model.dataclass(kw_only=True, slots=True, table="aliased_children_r2")
class _AliasedChild(model.Model):
    id: TypingAnnotated[int | None, Column(primary_key=True)] = None
    parent_id: int = 0


def test_model_aliased_relation_forward_ref_allowed() -> None:
    assert "children" in _AliasedParent.__karu_model_spec__.relation_fields  # type: ignore[attr-defined]


@model.dataclass(kw_only=True, slots=True, table="oom_children_r2")
class _ChildR2(model.Model):
    id: TypingAnnotated[int | None, Column(primary_key=True)] = None
    parent_id: int = 0
    rank: int = 0


@model.dataclass(kw_only=True, slots=True, table="oom_parents_r2")
class _ParentR2(model.Model):
    id: TypingAnnotated[int | None, Column(primary_key=True)] = None
    name: str = ""
    latest: TypingAnnotated[
        _ChildR2 | None,
        HasOneOfMany(_ChildR2, foreign_key="parent_id", order_by="rank", direction="desc"),
    ] = field(default=None, init=False, repr=False)


async def test_has_one_of_many_caller_ordering_tiebreak_and_lock_sql(tmp_path: Path) -> None:
    db_path = tmp_path / "oom_r2.db"
    captured_sql: list[str] = []

    async def up(s: Schema) -> None:
        await s.create("oom_parents_r2", lambda t: (t.id(), t.string("name")))
        await s.create(
            "oom_children_r2", lambda t: (t.id(), t.integer("parent_id"), t.integer("rank"))
        )

    app = App(
        Options(
            env=read_testing_env({"DB_URL": f"sqlite+aiosqlite:///{db_path}"}),
            migrations=(Migration("001_oom", up=up),),
            query_listeners=(lambda ev: captured_sql.append(ev.sql),),
        )
    )
    try:
        async with app.scope():
            await app.migrator().run()
            p1 = await model.create(_ParentR2, {"name": "a"})
            c_low = await model.create(_ChildR2, {"parent_id": p1.id, "rank": 1})
            await model.create(_ChildR2, {"parent_id": p1.id, "rank": 10})
            c_tie2 = await model.create(_ChildR2, {"parent_id": p1.id, "rank": 10})

            asc_rows = (
                await model.query(_ParentR2)
                .with_where("latest", lambda q: q.order_by("rank", "asc"))
                .get()
            )
            assert asc_rows[0].latest is not None and asc_rows[0].latest.id == c_low.id

            unlocked = await model.query(_ParentR2).with_("latest").get()
            captured_sql.clear()
            locked = (
                await model.query(_ParentR2)
                .with_where("latest", lambda q: q.lock_for_update())
                .get()
            )
            assert unlocked[0].latest is not None and locked[0].latest is not None
            assert unlocked[0].latest.id == c_tie2.id
            assert locked[0].latest.id == unlocked[0].latest.id
            assert all("row_number" not in sql.lower() for sql in captured_sql)

            # Joined ordering on other.rank must not suppress target table's rank ordering.
            from karu.model._eager_one_of_many import load_has_one_of_many_rows
            from karu.model.meta import model_spec
            from karu.model.query import ModelQuery

            joined_q = (
                app.db.table("oom_children_r2")
                .join("oom_parents_r2", "oom_parents_r2.id", "=", "oom_children_r2.parent_id")
                .select("oom_children_r2.*")
                .order_by("oom_parents_r2.id")
            )
            joined_rows = await load_has_one_of_many_rows(
                _ChildR2,
                ModelQuery(_ChildR2, model_spec(_ChildR2), app.db, joined_q),
                "parent_id",
                HasOneOfMany(_ChildR2, order_by="rank", direction="desc"),
                app.db,
                False,
            )
            assert joined_rows[0].id == c_tie2.id

            # Invalid direction must still raise even when caller already ordered by pk.
            with pytest.raises(ValueError, match="Invalid sort direction"):
                await load_has_one_of_many_rows(
                    _ChildR2,
                    model.query(_ChildR2).order_by("id").limit(1),
                    "parent_id",
                    HasOneOfMany(_ChildR2, order_by="rank", direction="typo"),
                    app.db,
                    False,
                )
    finally:
        await app.close()


async def test_validation_empty_dict_and_json_preserve_defaults() -> None:
    @dataclass
    class Form:
        color: str = "teal"
        note: Sometimes[str] = field(default_factory=Sometimes)

    seen: list[dict[str, Any]] = []

    def _capture(val: Any, ctx: Any) -> str:
        del val
        seen.append(dict(ctx.data))
        return "fail"

    for payload in ({}, b"{}"):
        with pytest.raises(ValidationError):
            await validate(Form, payload, FieldRule("color", (_capture,)))
        assert seen[-1] == {"color": "teal"}


@job(queue="default")
@dataclass(slots=True)
class _CountJob:
    label: str

    async def handle(self) -> None:
        pass


async def test_queue_pending_and_failed_counts_consistent(tmp_path: Path) -> None:
    db_path = tmp_path / "q_r2.db"
    app = App(
        Options(
            env=read_testing_env({"DB_URL": f"sqlite+aiosqlite:///{db_path}"}),
            migrations=(Migration("001_q", up=create_queue_tables),),
            jobs=(_CountJob,),
        )
    )
    try:
        async with app.scope():
            await app.migrator().run()
            db_drv, mem_drv = DatabaseDriver(app.db), MemoryDriver()
            mgr = QueueManager({"db": db_drv, "mem": mem_drv}, default="db")
            mgr.register_job(_CountJob)
            await mgr.dispatch(_CountJob("d"), connection="db")
            await mgr.dispatch(_CountJob("m"), connection="mem")
            assert await db_drv.pop(["default"]) is not None
            assert await mem_drv.pop(["default"]) is not None
            assert await mgr.pending_count("default", connection="db") == 0
            assert await mgr.pending_count("default", connection="mem") == 0
            assert await mgr.failed_count(connection="db") == 0
            assert await mgr.failed_count(connection="mem") == 0
    finally:
        await app.close()


def test_echo_raw_disables_ansi_highlighting() -> None:
    buf = io.StringIO()
    ctx = ConsoleContext(
        console=RichConsole(file=buf, force_terminal=True, color_system="truecolor")
    )
    ctx.echo_raw(json.dumps([{"ok": True, "n": 42}]))
    raw = buf.getvalue()
    assert "\x1b[" not in raw
    assert json.loads(raw) == [{"ok": True, "n": 42}]


def test_wide_table_disables_repr_highlighting_on_truecolor_tty() -> None:
    buf = io.StringIO()
    ctx = ConsoleContext(
        console=RichConsole(
            file=buf, width=40, height=25, force_terminal=True, color_system="truecolor"
        )
    )
    ctx.table(
        ("Name", "Batch", "Filters"),
        [("long_migration_name_that_exceeds_40_cols", "1", "when,between(09:00-17:00)")],
        title="Wide Table",
        no_wrap_columns=("Batch", "Filters"),
    )
    out = buf.getvalue()
    assert "\x1b[" not in out
    assert " 1 " in out
    assert "when,between(09:00-17:00)" in out


def test_filter_listed_keys_single_pass_generator() -> None:
    assert filter_listed_keys(iter(["root.txt", "other/x"]), "roo") == ["root.txt"]
    assert filter_listed_keys(iter(["alpha", "alpha/file.txt"]), "alpha") == [
        "alpha",
        "alpha/file.txt",
    ]


def test_fs_read_nofollow_dir_and_atomic_write_mode(tmp_path: Path) -> None:
    assert read_nofollow(tmp_path) is None
    target = tmp_path / "secret.bin"
    atomic_write(tmp_path, target, b"ok", mode=0o600)
    assert read_nofollow(target) == b"ok"


def test_make_job_validation_and_camel_to_snake(tmp_path: Path) -> None:
    assert camel_to_snake("My_Job") == "my_job"
    for bad in ("class", "Foo\n", "A" * 65):
        with pytest.raises(ValueError, match="Invalid job name"):
            scaffold_job_file(bad, tmp_path)
    created = scaffold_job_file("A" * 64, tmp_path)
    compile(render_job_source("A" * 64), str(created), "exec")
