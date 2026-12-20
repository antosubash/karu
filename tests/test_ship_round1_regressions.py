"""Regression tests for Round 1 Pass 1 /ship review findings."""

from __future__ import annotations

import dataclasses
import io
import json
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Any

import pytest
from rich.console import Console as RichConsole

from karu import App, Options, Routes, model, task
from karu._internal.errors import StartupError
from karu._internal.fs import atomic_write, read_nofollow
from karu._internal.scope import (
    create_background_context,
    current_app,
    current_unit,
    snapshot_for_finish,
)
from karu.config._models_phase6 import FilesystemsConfig
from karu.config.env import read_testing_env
from karu.config.models import SessionConfig
from karu.console.command import ConsoleContext
from karu.crypt import generate_key
from karu.db import DB
from karu.migrate import Migration
from karu.model import Column, HasOneOfMany
from karu.queue import DatabaseDriver, MemoryDriver, QueueManager, create_queue_tables, job
from karu.queue._make_job import camel_to_snake, render_job_source, scaffold_job_file
from karu.schema import Schema
from karu.seed import seeder
from karu.session import StartSession
from karu.storage.path_safety import filter_listed_keys
from karu.testing import RefreshDatabase, TestClient
from karu.validation import FieldRule, Sometimes, ValidationError, validate
from karu.web import Request, Response, back, text
from karu.web import json as json_response


async def test_explicit_tx_inside_task_run_rolls_back(tmp_path: Path) -> None:
    db_path = tmp_path / "task_tx.db"

    async def up(s: Schema) -> None:
        await s.create("items_r1", lambda t: (t.id(), t.string("name")))

    app = App(
        Options(
            env=read_testing_env({"DB_URL": f"sqlite+aiosqlite:///{db_path}"}),
            migrations=(Migration("001_items", up=up),),
        )
    )
    try:
        async with app.scope():
            await app.migrator().run()
            with pytest.raises(ExceptionGroup):

                async def _work() -> None:
                    async with app.db.transaction() as tx:
                        assert app.db.active_tx() is tx
                        await app.db.table("items_r1").insert({"name": "rolled-back"})
                        raise RuntimeError("boom")

                await task.run(_work)
            assert await app.db.table("items_r1").count() == 0
    finally:
        await app.close()


async def test_seeder_preserves_tx_and_switches_foreign_app_scope(tmp_path: Path) -> None:
    db_a = tmp_path / "a.db"
    db_b = tmp_path / "b.db"

    async def up(s: Schema) -> None:
        await s.create("rows_r1", lambda t: (t.id(), t.string("name")))

    seen_apps: list[Any] = []

    async def _seed_b(db: DB) -> None:
        seen_apps.append(current_app())
        await db.table("rows_r1").insert({"name": "from-seed"})

    app_a = App(
        Options(
            env=read_testing_env({"DB_URL": f"sqlite+aiosqlite:///{db_a}"}),
            migrations=(Migration("001_rows", up=up),),
        )
    )
    app_b = App(
        Options(
            env=read_testing_env({"DB_URL": f"sqlite+aiosqlite:///{db_b}"}),
            migrations=(Migration("001_rows", up=up),),
            seeders=(seeder("b", _seed_b),),
        )
    )
    try:
        await app_a.migrator().run()
        await app_b.migrator().run()
        with pytest.raises(RuntimeError, match="abort"):
            async with app_b.db.transaction():
                await app_b.seeder().run()
                raise RuntimeError("abort")
        assert await app_b.db.table("rows_r1").count() == 0
        async with app_a.scope():
            await app_b.seeder().run()
            assert current_app() is app_a
        assert seen_apps[-1] is app_b
        assert await app_b.db.table("rows_r1").count() == 1
    finally:
        await app_a.close()
        await app_b.close()


@job(queue="default")
@dataclass(slots=True)
class _DeferredJob:
    label: str

    async def handle(self) -> None:
        pass


async def test_refresh_database_defers_after_commit_and_clears_detached_contexts(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "refresh_r1.db"
    mem_drv = MemoryDriver()

    def web(router: Any) -> None:
        async def dispatch_handler(r: Request) -> Response:
            del r
            await r_app.queue.dispatch(_DeferredJob("http"))
            return json_response({"in_tx": r_app.db.in_transaction()})

        router.post("/dispatch", dispatch_handler)

    r_app = App(
        Options(
            env=read_testing_env({"DB_URL": f"sqlite+aiosqlite:///{db_path}"}),
            routes=Routes(web=web),
            jobs=(_DeferredJob,),
            queue_connections={"default": mem_drv},
        )
    )
    try:
        async with TestClient(r_app) as client:
            async with RefreshDatabase(r_app):
                res = await client.post("/dispatch")
                assert res.status_code == 200
                assert res.json() == {"in_tx": True}
                assert await mem_drv.size("default") == 0

                async with r_app.scope():
                    unit = current_unit()
                    assert unit is not None
                    bg_ctx = create_background_context(unit)
                    fin_ctx = snapshot_for_finish()
                    assert bg_ctx.run(r_app.db.in_transaction) is False
                    assert fin_ctx.run(r_app.db.in_transaction) is False
            assert await mem_drv.size("default") == 0
    finally:
        await r_app.close()


async def test_session_store_isolation_and_clock_proxy(tmp_path: Path) -> None:
    file_dir = tmp_path / "sessions"
    key = generate_key()

    def web(router: Any) -> None:
        async def mem_set(r: Request) -> Response:
            r.session.put("src", "mem")
            return json_response({"src": "mem", "seen": r.session.get("src")})

        async def file_set(r: Request) -> Response:
            r.session.put("src", "file")
            return json_response({"src": "file"})

        mem_cfg = SessionConfig(driver="memory", cookie="mem_sess", secure=False, lifetime=60.0)
        file_cfg = SessionConfig(driver="file", cookie="file_sess", secure=False, lifetime=60.0)
        router.middleware(StartSession(cfg=mem_cfg)).group(lambda rt: rt.get("/mem", mem_set))
        router.middleware(StartSession(cfg=file_cfg)).group(lambda rt: rt.get("/file", file_set))

    env = read_testing_env(
        {"APP_KEY": key, "SESSION_FILES_PATH": str(file_dir), "CACHE_DRIVER": "memory"}
    )
    app = App(Options(env=env, routes=Routes(web=web)))
    try:
        await app.cache.put("k", "v", ttl=60.0)
        async with TestClient(app) as client:
            assert (await client.get("/mem")).status_code == 200
            assert (await client.get("/file")).status_code == 200
            assert list(file_dir.iterdir())
            assert await app.cache.get("k") == "v"
            client.travel(timedelta(hours=1))
            assert await app.cache.get("k") is None
    finally:
        await app.close()


@pytest.mark.parametrize(
    ("extra_env", "expected"),
    [
        ({"FILESYSTEM_DISK": "s3"}, "S3_BUCKET"),
        ({"MAIL_MAILER": "resend"}, "RESEND_API_KEY"),
        ({"SESSION_DRIVER": "redis"}, "REDIS_URL"),
    ],
)
def test_boot_validation_rejects_missing_backend_prereqs(
    extra_env: dict[str, str], expected: str
) -> None:
    with pytest.raises(StartupError, match=expected):
        App(Options(env=read_testing_env(extra_env)))


async def test_failover_cache_handles_unwritable_dir(tmp_path: Path) -> None:
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("file", encoding="utf-8")
    app = App(
        Options(env=read_testing_env({"CACHE_DRIVER": "failover", "CACHE_PATH": str(blocker)}))
    )
    try:
        assert await app.cache.put("hello", "world", ttl=30.0) is True
        assert await app.cache.get("hello") == "world"
    finally:
        await app.close()


def test_model_unresolved_ordinary_field_still_raises() -> None:
    class _BadModel(model.Model):
        id: Annotated[int | None, Column(primary_key=True)] = None
        amount: Any = 0

    _BadModel.__annotations__["amount"] = "NoSuchFieldType"
    with pytest.raises(NameError, match="NoSuchFieldType"):
        model.dataclass(kw_only=True, slots=True, table="bad_models_r1")(_BadModel)


@model.dataclass(kw_only=True, slots=True, table="oom_children")
class _ChildR1(model.Model):
    id: Annotated[int | None, Column(primary_key=True)] = None
    parent_id: int = 0
    rank: int = 0


@model.dataclass(kw_only=True, slots=True, table="oom_parents")
class _ParentR1(model.Model):
    id: Annotated[int | None, Column(primary_key=True)] = None
    name: str = ""
    latest: Annotated[
        _ChildR1 | None,
        HasOneOfMany(_ChildR1, foreign_key="parent_id", order_by="rank", direction="desc"),
    ] = field(default=None, init=False, repr=False)


async def test_has_one_of_many_caller_ordering_and_lock_fallback(tmp_path: Path) -> None:
    db_path = tmp_path / "oom_r1.db"

    async def up(s: Schema) -> None:
        await s.create("oom_parents", lambda t: (t.id(), t.string("name")))
        await s.create(
            "oom_children", lambda t: (t.id(), t.integer("parent_id"), t.integer("rank"))
        )

    app = App(
        Options(
            env=read_testing_env({"DB_URL": f"sqlite+aiosqlite:///{db_path}"}),
            migrations=(Migration("001_oom", up=up),),
        )
    )
    try:
        async with app.scope():
            await app.migrator().run()
            p1 = await model.create(_ParentR1, {"name": "a"})
            c_low = await model.create(_ChildR1, {"parent_id": p1.id, "rank": 1})
            await model.create(_ChildR1, {"parent_id": p1.id, "rank": 10})
            rows = (
                await model.query(_ParentR1)
                .with_where("latest", lambda q: q.order_by("rank", "asc"))
                .get()
            )
            assert rows[0].latest is not None and rows[0].latest.id == c_low.id
            locked = (
                await model.query(_ParentR1)
                .with_where("latest", lambda q: q.lock_for_update())
                .get()
            )
            assert locked[0].latest is not None and locked[0].latest.rank == 10
    finally:
        await app.close()


async def test_previous_url_preserves_percent_encoding() -> None:
    async def show_product(r: Request) -> Response:
        return text(r.path)

    async def submit(r: Request) -> Response:
        return back(r, fallback="/")

    def web(router: Any) -> None:
        router.middleware(StartSession()).group(
            lambda rt: (rt.get("/products/{slug}", show_product), rt.post("/submit", submit))
        )

    env = read_testing_env(
        {
            "APP_KEY": generate_key(),
            "SESSION_DRIVER": "memory",
            "SESSION_SECURE_COOKIE": "false",
        }
    )
    app = App(Options(env=env, routes=Routes(web=web)))
    try:
        async with TestClient(app) as client:
            resp = await client.get("/products/a%23b", headers={"Accept": "text/html"})
            assert resp.status_code == 200, resp.text
            res = await client.post("/submit", follow_redirects=False)
            assert res.status_code == 302
            assert "/products/a%23b" in res.headers["location"]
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


async def test_queue_pending_and_failed_counts_consistent(tmp_path: Path) -> None:
    db_path = tmp_path / "q_r1.db"
    app = App(
        Options(
            env=read_testing_env({"DB_URL": f"sqlite+aiosqlite:///{db_path}"}),
            migrations=(Migration("001_q", up=create_queue_tables),),
            jobs=(_DeferredJob,),
        )
    )
    try:
        async with app.scope():
            await app.migrator().run()
            db_drv = DatabaseDriver(app.db)
            mem_drv = MemoryDriver()
            mgr = QueueManager({"db": db_drv, "mem": mem_drv}, default="db")
            mgr.register_job(_DeferredJob)
            await mgr.dispatch(_DeferredJob("d"), connection="db")
            await mgr.dispatch(_DeferredJob("m"), connection="mem")
            reserved_db = await db_drv.pop(["default"])
            reserved_mem = await mem_drv.pop(["default"])
            assert reserved_db is not None and reserved_mem is not None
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
    with pytest.raises(ValueError, match="Invalid job name"):
        scaffold_job_file("class", tmp_path)
    with pytest.raises(ValueError, match="Invalid job name"):
        scaffold_job_file("Foo\n", tmp_path)
    with pytest.raises(ValueError, match="Invalid job name"):
        scaffold_job_file("A" * 65, tmp_path)
    created = scaffold_job_file("A" * 64, tmp_path)
    compile(render_job_source("A" * 64), str(created), "exec")


def test_dataclass_positional_field_order_preserved() -> None:
    opt_names = [f.name for f in dataclasses.fields(Options)]
    assert opt_names[-3:] == ["log_secret_keys", "log_extra_processors", "configure_views"]
    fs_names = [f.name for f in dataclasses.fields(FilesystemsConfig)]
    assert fs_names[-1] == "s3_force_path_style"
