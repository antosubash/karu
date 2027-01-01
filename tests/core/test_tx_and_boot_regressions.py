"""Transaction isolation, scope, session, cache, and boot regression tests."""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from karu import App, Options, Routes, task
from karu._internal.errors import StartupError
from karu._internal.scope import (
    create_background_context,
    current_app,
    current_unit,
    enter_unit,
    snapshot_for_finish,
)
from karu.config._models_storage import FilesystemsConfig
from karu.config.env import read_testing_env
from karu.config.models import SessionConfig
from karu.crypt import generate_key
from karu.db import DB
from karu.migrate import Migration
from karu.queue import MemoryDriver, job
from karu.schema import Schema
from karu.seed import seeder
from karu.session import StartSession
from karu.session._resolve import SESSION_STORE_SCOPE_KEY, request_session_store
from karu.testing import RefreshDatabase, TestClient
from karu.web import Request, Response, back, json_response, text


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
    inserted_before_boom: list[int] = []
    try:
        async with app.scope():
            await app.migrator().run()
            with pytest.raises(ExceptionGroup) as exc_info:

                async def _work() -> None:
                    async with app.db.transaction() as tx:
                        assert app.db.active_tx() is tx
                        await app.db.table("items_r1").insert({"name": "rolled-back"})
                        inserted_before_boom.append(await app.db.table("items_r1").count())
                        raise RuntimeError("boom")

                await task.run(_work)
            assert inserted_before_boom == [1]
            assert len(exc_info.value.exceptions) == 1
            assert isinstance(exc_info.value.exceptions[0], RuntimeError)
            assert str(exc_info.value.exceptions[0]) == "boom"
            assert await app.db.table("items_r1").count() == 0
    finally:
        await app.close()


async def test_seeder_preserves_tx_and_switches_foreign_app_scope(tmp_path: Path) -> None:
    db_a, db_b = tmp_path / "a.db", tmp_path / "b.db"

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


async def test_refresh_db_defers_after_commit_and_isolates_foreign_tx(tmp_path: Path) -> None:
    db_a, db_b = tmp_path / "refresh_a.db", tmp_path / "refresh_b.db"
    mem_drv = MemoryDriver()

    def web(router: Any) -> None:
        async def dispatch_handler(request: Request) -> Response:
            del request
            await r_app.queue.dispatch(_DeferredJob("http"))
            return json_response({"in_tx": r_app.db.in_transaction()})

        router.post("/dispatch", dispatch_handler)

    r_app = App(
        Options(
            env=read_testing_env({"DB_URL": f"sqlite+aiosqlite:///{db_a}"}),
            routes=Routes(web=web),
            jobs=(_DeferredJob,),
            queue_connections={"default": mem_drv},
        )
    )
    other = App(Options(env=read_testing_env({"DB_URL": f"sqlite+aiosqlite:///{db_b}"})))
    try:
        async with TestClient(r_app) as client:
            async with RefreshDatabase(r_app):
                res = await client.post("/dispatch")
                assert res.status_code == 200
                assert res.json() == {"in_tx": True}
                assert await mem_drv.size("default") == 0

                async with other.db.transaction() as other_tx:
                    async with enter_unit(r_app):
                        assert r_app.db.in_transaction() is True
                        assert other.db.in_transaction() is False
                        unit = current_unit()
                        assert unit is not None
                        bg_ctx = create_background_context(unit)
                        assert bg_ctx.run(r_app.db.in_transaction) is True
                        assert bg_ctx.run(other.db.in_transaction) is False
                        assert snapshot_for_finish().run(r_app.db.in_transaction) is True
                        assert snapshot_for_finish().run(other.db.in_transaction) is False
                    assert other.db.active_tx() is other_tx
            assert await mem_drv.size("default") == 0
    finally:
        await other.close()
        await r_app.close()


async def test_session_store_isolation_falsey_store_and_clock_proxy(tmp_path: Path) -> None:
    class _FalseyStore:
        def __bool__(self) -> bool:
            return False

    class _DummyReq:
        def __init__(self, app: Any, scope: dict[str, Any]) -> None:
            self.app = app
            self.scope = scope

    file_dir = tmp_path / "sessions"
    env = read_testing_env({"APP_KEY": generate_key(), "CACHE_DRIVER": "memory"})

    def web(router: Any) -> None:
        async def mem_h(request: Request) -> Response:
            request.session.put("s", "m")
            return text("m")

        async def file_h(request: Request) -> Response:
            request.session.put("s", "f")
            return text("f")

        mem_cfg = SessionConfig(driver="memory", cookie="mem_sess", secure=False, lifetime=60.0)
        file_cfg = SessionConfig(
            driver="file",
            cookie="file_sess",
            secure=False,
            lifetime=60.0,
            files_path=str(file_dir),
        )
        router.middleware(StartSession(cfg=mem_cfg)).group(lambda rt: rt.get("/mem", mem_h))
        router.middleware(StartSession(cfg=file_cfg)).group(lambda rt: rt.get("/file", file_h))

    app = App(
        Options(
            env=env,
            routes=Routes(web=web),
            configure=lambda cfg, _: dataclasses.replace(
                cfg, session=dataclasses.replace(cfg.session, files_path=str(file_dir))
            ),
        )
    )
    try:
        falsey = _FalseyStore()
        dummy: Any = _DummyReq(app, {SESSION_STORE_SCOPE_KEY: falsey})
        assert request_session_store(dummy) is falsey
        await app.cache.put("k", "v", ttl=60.0)
        async with TestClient(app) as client:
            assert (await client.get("/mem")).status_code == 200
            assert (await client.get("/file")).status_code == 200
            assert list(file_dir.iterdir())
            client.travel(timedelta(hours=1))
            assert await app.cache.get("k") is None
    finally:
        await app.close()


@pytest.mark.parametrize(
    ("extra_env", "expected"),
    [
        ({"FILESYSTEM_DISK": "s3"}, "S3_BUCKET"),
        ({"SESSION_DRIVER": "redis"}, "REDIS_URL"),
    ],
)
def test_boot_validation_rejects_missing_backend_prereqs(
    extra_env: dict[str, str], expected: str
) -> None:
    with pytest.raises(StartupError, match=expected):
        App(Options(env=read_testing_env(extra_env)))


async def test_boot_validation_allows_mixed_case_custom_backends() -> None:
    custom_disk, custom_mailer = object(), object()
    app = App(
        Options(
            env=read_testing_env({"FILESYSTEM_DISK": "S3", "MAIL_MAILER": "SMTP"}),
            disks={"S3": custom_disk},
            mailers={"SMTP": custom_mailer},
        )
    )
    try:
        assert app.storage.disk() is custom_disk
        assert app.mail.use() is custom_mailer
    finally:
        await app.close()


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


async def test_previous_url_preserves_percent_encoding() -> None:
    async def show_product(request: Request) -> Response:
        return text(request.path)

    async def submit(request: Request) -> Response:
        return back(request, fallback="/")

    def web(router: Any) -> None:
        router.middleware(StartSession()).group(
            lambda rt: (rt.get("/products/{slug}", show_product), rt.post("/submit", submit))
        )

    env = read_testing_env(
        {"APP_KEY": generate_key(), "SESSION_DRIVER": "memory", "SESSION_SECURE_COOKIE": "false"}
    )
    app = App(Options(env=env, routes=Routes(web=web)))
    try:
        async with TestClient(app) as client:
            resp = await client.get("/products/a%23b", headers={"Accept": "text/html"})
            assert resp.status_code == 200
            res = await client.post("/submit", follow_redirects=False)
            assert res.status_code == 302
            assert "/products/a%23b" in res.headers["location"]
    finally:
        await app.close()


def test_dataclass_positional_field_order_preserved() -> None:
    assert [f.name for f in dataclasses.fields(Options)][-20:] == [
        "log_secret_keys",
        "log_extra_processors",
        "configure_views",
        "openapi",
        "metrics",
        "features",
        "feature_store",
        "notification_channels",
        "search_engine",
        "searchable_models",
        "workflows",
        "workflow_store",
        "ai_model",
        "ai_conversation_store",
        "settings",
        "settings_store",
        "verify",
        "audit",
        "audit_store",
        "ai_embedding_model",
    ]
    assert [f.name for f in dataclasses.fields(FilesystemsConfig)][-4] == "s3_force_path_style"
