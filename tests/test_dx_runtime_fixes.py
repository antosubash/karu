"""Regression tests for DX runtime & testing fixes (DX-006..DX-010, DX-012..DX-016, DX-025)."""

from __future__ import annotations

import builtins
import io
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote

import pytest
from rich.console import Console as RichConsole

from karu import App, Options, Routes
from karu import model as kmodel
from karu._internal.json import UNSET as INTERNAL_UNSET
from karu._internal.json import Sometimes as InternalSometimes
from karu._internal.scope import current_unit, without_transaction
from karu.cache.database import DatabaseStore, create_cache_tables
from karu.config.env import read_testing_env
from karu.console.command import ConsoleContext
from karu.crypt import generate_key
from karu.migrate import Migration
from karu.model.relations import BelongsTo, HasMany
from karu.process import PendingProcess
from karu.queue import (
    DiscardDriver,
    MemoryDriver,
    QueueFailedCommand,
    QueueManager,
    QueueRetryCommand,
    SyncDriver,
    job,
)
from karu.schedule import Schedule
from karu.schedule._helpers import require_croniter
from karu.schema import Blueprint, Schema
from karu.seed import seeder
from karu.session import (
    EncryptCookies,
    MemorySessionStore,
    StartSession,
    ValidateCSRFToken,
    create_sessions_table,
)
from karu.testing import RefreshDatabase, TestClient
from karu.validation import UNSET, Sometimes
from karu.web import Request
from karu.web.response import json as json_response

# ---------------------------------------------------------------------------
# DX-006: Lazy RedisSessionStore, redis.asyncio, and DatabaseDriver exports
# ---------------------------------------------------------------------------


def test_dx006_lazy_session_redis_and_queue_exports() -> None:
    code = """
import sys
import karu.session
assert "karu.redis.stores" not in sys.modules, "karu.session eagerly imported karu.redis.stores"
import karu.redis
assert "redis.asyncio" not in sys.modules, "karu.redis eagerly imported redis.asyncio"
import karu.queue
assert "karu.queue.database" not in sys.modules, "karu.queue eagerly imported karu.queue.database"
from karu.session import RedisSessionStore
from karu.queue import DatabaseBatchStore, DatabaseDriver, create_queue_tables
assert RedisSessionStore is not None
assert DatabaseDriver is not None
assert DatabaseBatchStore is not None
assert create_queue_tables is not None
"""
    res = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert res.returncode == 0, res.stderr or res.stdout


# ---------------------------------------------------------------------------
# DX-007: CACHE_DRIVER=database support
# ---------------------------------------------------------------------------


async def test_dx007_cache_driver_database(tmp_path: Path) -> None:
    db_path = tmp_path / "cache_dx007.sqlite"
    env = read_testing_env(
        {
            "CACHE_DRIVER": "database",
            "QUEUE_DRIVER": "database",
            "DB_URL": f"sqlite+aiosqlite:///{db_path}",
        }
    )
    app = App(Options(env=env))
    try:
        assert app.config.cache.driver == "database"
        await create_cache_tables(Schema(app.db))
        store = app.cache.use()._store
        assert isinstance(store, DatabaseStore)
        await app.cache.put("greeting", {"ok": True}, ttl=60.0)
        assert await app.cache.get("greeting") == {"ok": True}
        assert await app.cache.add("unique:job", 1, ttl=60.0) is True
        assert await app.cache.add("unique:job", 1, ttl=60.0) is False
    finally:
        await app.close()


# ---------------------------------------------------------------------------
# DX-008: Re-export Sometimes and UNSET from karu.validation
# ---------------------------------------------------------------------------


def test_dx008_validation_exports_sometimes_and_unset() -> None:
    import karu.validation as kv

    assert Sometimes is InternalSometimes
    assert UNSET is INTERNAL_UNSET
    assert "Sometimes" in kv.__all__
    assert "UNSET" in kv.__all__


# ---------------------------------------------------------------------------
# DX-009: QueueManager inspection helpers & queue:failed exit 0
# ---------------------------------------------------------------------------


@job
@dataclass(slots=True)
class _SampleJob:
    value: int = 1

    async def handle(self) -> None:
        return None


async def test_dx009_queue_counts_and_failed_command() -> None:
    mem = MemoryDriver()
    mgr = QueueManager(
        {"memory": mem, "discard": DiscardDriver()},
        default="memory",
    )
    mgr.register_driver("sync", SyncDriver(mgr))
    mgr.register_job(_SampleJob)

    assert await mgr.pending_count() == 0
    assert await mgr.failed_count() == 0
    assert await mgr.pending_count(connection="sync") == 0
    assert await mgr.failed_count(connection="sync") == 0
    assert await mgr.pending_count(connection="discard") == 0
    assert await mgr.failed_count(connection="discard") == 0

    env = await mgr.dispatch(_SampleJob(value=7))
    assert env is not None
    assert await mgr.pending_count() == 1
    popped = await mem.pop(("default",))
    assert popped is not None
    receipt_id, popped_env = popped
    await mem.fail(receipt_id, popped_env, RuntimeError("boom"), connection="memory")
    assert await mgr.pending_count() == 0
    assert await mgr.failed_count() == 1

    class _FakeApp:
        queue = mgr

    out = io.StringIO()
    cons = RichConsole(file=out, force_terminal=False, no_color=True)
    for conn in ("sync", "discard"):
        ctx = ConsoleContext(app=_FakeApp(), options={"connection": conn}, console=cons)
        assert await QueueFailedCommand().handle(ctx) == 0
    assert "does not store failed jobs" in out.getvalue()

    retry_ctx = ConsoleContext(
        app=_FakeApp(),
        args=("some-uuid",),
        options={"connection": "sync"},
        console=cons,
    )
    assert await QueueRetryCommand().handle(retry_ctx) == 1


# ---------------------------------------------------------------------------
# DX-010: Lazy StartSession(store=None)
# ---------------------------------------------------------------------------


def _make_session_app(
    driver: str,
    *,
    db_url: str | None = None,
    session_store: Any = None,
    tmp_path: Path | None = None,
) -> App:
    overrides: dict[str, str] = {
        "APP_KEY": generate_key(),
        "SESSION_DRIVER": driver,
        "SESSION_SECURE_COOKIE": "false",
    }
    if db_url is not None:
        overrides["DB_URL"] = db_url
    env = read_testing_env(overrides, root=tmp_path)

    def _routes(r: Any) -> None:
        async def bump(req: Request) -> Any:
            sess = req.session
            assert sess is not None
            count = int(sess.get("count", 0)) + 1
            sess.put("count", count)
            return json_response({"count": count, "token": sess.token()})

        r.get("/bump", bump)

    def _mw(stacks: Any) -> None:
        stacks.web.append(EncryptCookies())
        stacks.web.append(StartSession(lottery=(0, 100)))

    return App(
        Options(env=env, routes=Routes(web=_routes), middleware=_mw, session_store=session_store)
    )


async def test_dx010_lazy_start_session_drivers(tmp_path: Path) -> None:
    # memory driver cached per-App (not module global)
    app_a = _make_session_app("memory")
    app_b = _make_session_app("memory")
    try:
        async with TestClient(app_a) as ca, TestClient(app_b) as cb:
            assert (await ca.get("/bump")).json()["count"] == 1
            assert (await ca.get("/bump")).json()["count"] == 2
            assert (await cb.get("/bump")).json()["count"] == 1
    finally:
        await app_a.close()
        await app_b.close()

    # cookie driver
    app_cookie = _make_session_app("cookie")
    try:
        async with TestClient(app_cookie) as cc:
            assert (await cc.get("/bump")).json()["count"] == 1
            assert (await cc.get("/bump")).json()["count"] == 2
    finally:
        await app_cookie.close()

    # database driver
    db_path = tmp_path / "sess_dx010.sqlite"
    app_db = _make_session_app("database", db_url=f"sqlite+aiosqlite:///{db_path}")
    try:
        await create_sessions_table(Schema(app_db.db))
        async with TestClient(app_db) as cd:
            assert (await cd.get("/bump")).json()["count"] == 1
            assert (await cd.get("/bump")).json()["count"] == 2
    finally:
        await app_db.close()

    # file driver
    app_file = _make_session_app("file", tmp_path=tmp_path)
    try:
        async with TestClient(app_file) as cf:
            assert (await cf.get("/bump")).json()["count"] == 1
            assert (await cf.get("/bump")).json()["count"] == 2
    finally:
        await app_file.close()

    # explicit options.session_store wins over driver
    explicit = MemorySessionStore()
    app_exp = _make_session_app("database", session_store=explicit)
    try:
        async with TestClient(app_exp) as ce:
            assert (await ce.get("/bump")).json()["count"] == 1
            assert (await ce.get("/bump")).json()["count"] == 2
    finally:
        await app_exp.close()


# ---------------------------------------------------------------------------
# DX-012: Forward-ref HasMany/BelongsTo & app.scope() in SeedRunner/RefreshDatabase
# ---------------------------------------------------------------------------


@kmodel.dataclass
class _FwdClient(kmodel.Model):
    id: Annotated[int, kmodel.pk()]
    invoices: Annotated[list[_FwdInvoice], HasMany()] = ()  # type: ignore[assignment]  # ty: ignore[invalid-assignment]


@kmodel.dataclass
class _FwdInvoice(kmodel.Model):
    id: Annotated[int, kmodel.pk()]
    client_id: int
    client: Annotated[_FwdClient | None, BelongsTo()] = None


def test_dx012_forward_ref_relation_annotations() -> None:
    client_spec = kmodel.model_spec(_FwdClient)
    inv_spec = kmodel.model_spec(_FwdInvoice)
    assert "invoices" in client_spec.relation_fields
    assert isinstance(client_spec.relation_fields["invoices"], HasMany)
    assert "client" in inv_spec.relation_fields
    assert isinstance(inv_spec.relation_fields["client"], BelongsTo)


async def test_dx012_seeder_enters_app_scope_for_encrypted_fields(tmp_path: Path) -> None:
    db_path = tmp_path / "seed_dx012.sqlite"
    seen_units: list[bool] = []

    @kmodel.dataclass(table="secrets_dx012")
    class SecretItem(kmodel.Model):
        id: Annotated[int, kmodel.pk()]
        note: Annotated[str, kmodel.encrypted()]

    async def up(schema: Schema) -> None:
        def bp(t: Blueprint) -> None:
            t.id()
            t.text("note")

        await schema.create("secrets_dx012", bp)

    async def run_seed(db: Any) -> None:
        seen_units.append(current_unit() is not None)
        await kmodel.create(SecretItem, {"note": "top-secret-value"}, db=db)

    app = App(
        Options(
            env=read_testing_env(
                {
                    "APP_KEY": generate_key(),
                    "DB_URL": f"sqlite+aiosqlite:///{db_path}",
                }
            ),
            migrations=(Migration("001_secrets", up=up),),
            seeders=(seeder("secrets", run_seed),),
        )
    )
    try:
        async with RefreshDatabase(app, seed=True):
            assert seen_units == [True]
            row = await app.db.table("secrets_dx012").first()
            assert row is not None
            assert row["note"] != "top-secret-value"
    finally:
        await app.close()


# ---------------------------------------------------------------------------
# DX-013: Preserve RefreshDatabase transaction across enter_unit() on SQLite
# ---------------------------------------------------------------------------


async def test_dx013_refresh_database_persists_across_http_unit(tmp_path: Path) -> None:
    db_path = tmp_path / "refresh_dx013.sqlite"

    async def up(schema: Schema) -> None:
        def bp(t: Blueprint) -> None:
            t.id()
            t.string("name", 80).unique()

        await schema.create("items_dx013", bp)

    def _routes(r: Any) -> None:
        async def list_items(req: Request) -> Any:
            rows = await req.app.db.table("items_dx013").order_by("id", "asc").get()
            return json_response({"names": [row["name"] for row in rows]})

        async def add_item(req: Request) -> Any:
            payload = await req.json()
            async with req.app.db.transaction():
                await req.app.db.table("items_dx013").insert({"name": payload["name"]})
            return json_response({"ok": True}, status=201)

        r.get("/items", list_items)
        r.post("/items", add_item)

    app = App(
        Options(
            env=read_testing_env({"DB_URL": f"sqlite+aiosqlite:///{db_path}"}),
            routes=Routes(web=_routes),
            migrations=(Migration("001_items", up=up),),
        )
    )
    try:
        async with TestClient(app) as client:
            async with RefreshDatabase(app):
                await app.db.table("items_dx013").insert({"name": "before-http"})
                assert app.db.in_transaction() is True
                with without_transaction():
                    assert app.db.in_transaction() is False
                assert app.db.in_transaction() is True

                res = await client.get("/items")
                assert res.status_code == 200
                assert res.json() == {"names": ["before-http"]}

                created = await client.post("/items", json={"name": "from-http"})
                assert created.status_code == 201

                rows = await app.db.table("items_dx013").order_by("id", "asc").get()
                assert [r["name"] for r in rows] == ["before-http", "from-http"]

            # Rolled back cleanly after RefreshDatabase exits.
            assert await app.db.table("items_dx013").count() == 0
    finally:
        await app.close()


# ---------------------------------------------------------------------------
# DX-014: Reject bare str/bytes in PendingProcess.run() and start()
# ---------------------------------------------------------------------------


async def test_dx014_process_rejects_bare_str_and_bytes() -> None:
    proc = PendingProcess()
    for bad in ("echo hi", b"echo hi"):
        with pytest.raises(TypeError, match="shell\\(\\)"):
            await proc.run(bad)  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
        with pytest.raises(TypeError, match="shell\\(\\)"):
            await proc.start(bad)  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]


# ---------------------------------------------------------------------------
# DX-016: Readable XSRF-TOKEN cookie & URL-decoded X-XSRF-TOKEN header
# ---------------------------------------------------------------------------


async def test_dx016_xsrf_cookie_readable_and_url_decoded() -> None:
    store = MemorySessionStore()

    def _routes(r: Any) -> None:
        async def form(req: Request) -> Any:
            assert req.session is not None
            return json_response({"token": req.session.token()})

        async def submit(req: Request) -> Any:
            return json_response({"ok": True})

        r.get("/form", form)
        r.post("/submit", submit)

    def _mw(stacks: Any) -> None:
        stacks.web.append(EncryptCookies())
        stacks.web.append(StartSession(store, lottery=(0, 100)))
        stacks.web.append(ValidateCSRFToken())

    app = App(
        Options(
            env=read_testing_env(
                {
                    "APP_KEY": generate_key(),
                    "SESSION_SECURE_COOKIE": "false",
                }
            ),
            routes=Routes(web=_routes),
            middleware=_mw,
        )
    )
    try:
        async with TestClient(app) as client:
            res = await client.get("/form")
            assert res.status_code == 200
            tok = res.json()["token"]
            assert res.cookies.get("XSRF-TOKEN") == tok

            # Verify HttpOnly is NOT set on XSRF-TOKEN
            set_cookies = res.headers.get_list("set-cookie")
            xsrf_hdr = next(h for h in set_cookies if h.startswith("XSRF-TOKEN="))
            assert "httponly" not in xsrf_hdr.lower()

            # Raw header passes
            assert (await client.post("/submit", headers={"X-XSRF-TOKEN": tok})).status_code == 200
            # URL-encoded header passes
            encoded_tok = quote(tok, safe="")
            assert (
                await client.post("/submit", headers={"X-XSRF-TOKEN": encoded_tok})
            ).status_code == 200
    finally:
        await app.close()


# ---------------------------------------------------------------------------
# DX-025 & DX-015(1): Schedule.tasks, ScheduledTask.description, uv add hint
# ---------------------------------------------------------------------------


def test_dx025_and_dx015_schedule_tasks_and_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    sched = Schedule()
    task = sched.call(lambda: None).description("cleanup old rows")
    assert sched.tasks == sched.events()
    assert len(sched.tasks) == 1
    assert task.description_text == "cleanup old rows"

    real_import = builtins.__import__

    def _block_croniter(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "croniter":
            raise ImportError("blocked for test")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _block_croniter)
    with pytest.raises(RuntimeError, match='uv add "karu\\[schedule\\]"'):
        require_croniter()


# ---------------------------------------------------------------------------
# DX-028: TestClient.inertia_headers() includes active X-Inertia-Version
# ---------------------------------------------------------------------------


def test_dx028_test_client_inertia_headers_includes_version() -> None:
    opts = Options(inertia_version=lambda: "abc123")
    client = TestClient(opts)
    headers = client.inertia_headers({"Accept": "application/json"})
    assert headers == {
        "X-Inertia": "true",
        "X-Inertia-Version": "abc123",
        "Accept": "application/json",
    }


# ---------------------------------------------------------------------------
# DX-029: Strip Pydantic "Value error, " / "Assertion failed, " prefixes
# ---------------------------------------------------------------------------


def test_dx029_extract_pydantic_errors_strips_value_error_prefix() -> None:
    from pydantic import BaseModel, ValidationError, field_validator

    from karu.validation._format import extract_pydantic_errors

    class _EmailForm(BaseModel):
        email: str

        @field_validator("email")
        @classmethod
        def check_email(cls, v: str) -> str:
            if "@" not in v:
                raise ValueError("Please enter a valid email address.")
            return v

    try:
        _EmailForm(email="not-an-email")
    except ValidationError as exc:
        errors, _ = extract_pydantic_errors(exc, _EmailForm)
        assert errors["email"] == ["Please enter a valid email address."]
    else:
        raise AssertionError("Expected ValidationError")
