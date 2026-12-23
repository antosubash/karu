"""Unit and CLI tests for karu.schema, karu.migrate, App wiring, and architectural invariants."""

from __future__ import annotations

import ast
from datetime import UTC, datetime
from pathlib import Path

import pytest

from karu import App, Options, Registrar, Routes, StartupError
from karu._internal.json import SecretStr
from karu.config import Env, read_testing_env
from karu.config.models import DatabaseConfig
from karu.console.builtin import standalone_commands
from karu.db import DialectCapabilityError, open_db
from karu.migrate import Migration, Migrator
from karu.routing import Router
from karu.schema import Blueprint, Schema, dump_schema
from karu.testing import TestClient
from karu.web import Request, Response
from karu.web import json as json_response


async def test_sqlite_capability_guards_and_fk_preserving_batch_alter(tmp_path: Path) -> None:
    db_file = tmp_path / "guards.db"
    db = open_db(DatabaseConfig(url=SecretStr(f"sqlite+aiosqlite:///{db_file}")))
    try:
        s = Schema(db)
        with pytest.raises(DialectCapabilityError):
            await s.ensure_vector_extension()

        bp = Blueprint("docs")
        bp.vector("embedding", 3)
        with pytest.raises(DialectCapabilityError):
            await s.create("docs", lambda t: (t.id(), t.vector("embedding", 3)))

        await s.create("parents", lambda t: (t.id(), t.string("name", 80)))
        await s.create(
            "children",
            lambda t: (
                t.id(),
                t.foreign_id("parent_id").constrained("parents", on_delete="CASCADE"),
                t.string("label", 80),
            ),
        )
        parent = await db.table("parents").insert({"name": "p1"}, returning=("id",))
        pid = parent.rows[0]["id"]
        await db.table("children").insert({"parent_id": pid, "label": "c1"})

        with pytest.raises(DialectCapabilityError):
            await s.alter(
                "children", lambda t: t.index(("label",), name="idx_conc_fail", online=True)
            )

        await s.alter(
            "children",
            lambda t: (t.string("extra", 40).nullable(), t.string("label", 160).change()),
        )
        assert await s.has_column("children", "extra")
        assert await db.table("children").count() == 1
        fks = await s.foreign_keys("children")
        assert any(fk["referred_table"] == "parents" for fk in fks)

        await s.rename("children", "child_items")
        assert await s.has_table("child_items")
        await s.drop("child_items")
        assert not await s.has_table("child_items")
    finally:
        await db.close()


async def test_migrator_schema_dump_bootstrap_and_cli_commands(tmp_path: Path) -> None:
    src_db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        src_schema = Schema(src_db)
        await src_schema.create("preloaded", lambda t: (t.id(), t.string("name", 60)))
        ddl = await dump_schema(src_db)
    finally:
        await src_db.close()

    async def _m1(s: Schema) -> None:
        await s.create("widgets", lambda t: (t.id(), t.string("code", 40).unique()))

    m1 = Migration(name="m20260101000001_create_widgets", up=_m1)
    db_file = tmp_path / "app.db"
    env = Env(
        {
            **read_testing_env({"DB_URL": f"sqlite+aiosqlite:///{db_file}"}).as_dict(),
        },
        root=tmp_path,
    )
    opts = Options(env=env, migrations=(m1,), schema_dump=ddl)

    async with TestClient(opts) as client:
        client.freeze_time(datetime(2026, 5, 1, 9, 30, 0, tzinfo=UTC))
        status_before = await client.command().run("migrate:status")
        assert status_before.exit_code == 0
        assert "Pending" in status_before.output

        mig_res = await client.command().run("migrate")
        assert mig_res.exit_code == 0
        assert "m20260101000001_create_widgets" in mig_res.output
        assert await Schema(client.app.db).has_table("preloaded")
        assert await Schema(client.app.db).has_table("widgets")

        # Idempotent re-run
        mig_again = await client.command().run("migrate")
        assert mig_again.exit_code == 0
        assert "Nothing to migrate" in mig_again.output

        status_after = await client.command().run("migrate:status")
        assert status_after.exit_code == 0
        assert "Ran" in status_after.output

        dump_out = tmp_path / "out" / "schema.sql"
        dump_res = await client.command().run("schema:dump", f"--output={dump_out}")
        assert dump_res.exit_code == 0
        assert "widgets" in dump_out.read_text(encoding="utf-8")

        make_res = await client.command().run("make:migration", "CreateAuditLogs")
        assert make_res.exit_code == 0
        migrations_dir = tmp_path / "app" / "database" / "migrations"
        created_path = migrations_dir / "m20260501093000_create_audit_logs.py"
        assert created_path.is_file()
        assert "MIGRATION = Migration(" in created_path.read_text(encoding="utf-8")

        bad_make = await client.command().run("make:migration", "../bad-name")
        assert bad_make.exit_code == 1

        fresh_res = await client.command().run("migrate:fresh")
        assert fresh_res.exit_code == 0
        assert await Schema(client.app.db).has_table("widgets")

    # standalone_commands must NOT include migrate commands
    standalone_names = {c.name for c in standalone_commands()}
    assert "migrate" not in standalone_names
    assert "migrate:fresh" not in standalone_names
    assert "schema:dump" not in standalone_names


async def test_migrate_fresh_requires_confirmation_in_production(tmp_path: Path) -> None:
    db_file = tmp_path / "prod.db"
    env = read_testing_env({"APP_ENV": "production", "DB_URL": f"sqlite+aiosqlite:///{db_file}"})
    async with TestClient(Options(env=env)) as client:
        cancelled = await client.command().answer("n").run("migrate:fresh")
        assert cancelled.exit_code == 1
        assert "cancelled" in cancelled.output.lower()

        forced = await client.command().run("migrate:fresh", "--force")
        assert forced.exit_code == 0


async def test_app_boot_validation_events_and_lazy_db_shutdown(tmp_path: Path) -> None:
    async def _noop(s: Schema) -> None:
        del s

    dup_a = Migration(name="m001_dup", up=_noop)
    dup_b = Migration(name="m001_dup", up=_noop)
    with pytest.raises(StartupError, match="Duplicate migration name"):
        App(Options(env=read_testing_env(), migrations=(dup_a, dup_b)))

    # Events wired from package + app options, including after_commit deferral
    class _ItemCreated:
        def __init__(self, name: str) -> None:
            self.name = name

    log: list[str] = []

    class _Pkg:
        def register(self, r: Registrar) -> None:
            r.listen(_ItemCreated, lambda ev: log.append(f"pkg:{ev.name}"))

    def _app_listener(ev: _ItemCreated) -> None:
        log.append(f"app_after:{ev.name}")

    db_file = tmp_path / "events.db"

    def api(router: Router) -> None:
        async def create(req: Request) -> Response:
            del req
            from karu import db, event

            async with db.transaction():
                await event.dispatch(_ItemCreated("widget"))
                assert log == ["pkg:widget"]
            return json_response({"log": log})

        router.post("/items", create)

    app = App(
        Options(
            env=read_testing_env({"DB_URL": f"sqlite+aiosqlite:///{db_file}"}),
            packages=(_Pkg(),),
            listeners=((_ItemCreated, _app_listener, True),),
            routes=Routes(api=api),
        )
    )
    assert app._db is None  # lazy until accessed
    async with TestClient(app) as client:
        res = await client.post("/api/items")
        res.assert_ok().assert_json({"log": ["pkg:widget", "app_after:widget"]})
        assert app._owns_db is True
    # Shutdown closed and cleared the owned DB
    assert app._db is None

    # Injected opts.db is not closed by App shutdown
    ext_db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        ext_app = App(Options(env=read_testing_env(), db=ext_db))
        async with ext_app:
            assert ext_app.db is ext_db
        assert ext_app._owns_db is False
        assert await ext_db.scalar("SELECT 1") == 1
    finally:
        await ext_db.close()

    # Migrator records timestamps from injected clock
    frozen = datetime(2026, 7, 1, 12, 0, 0, tzinfo=UTC)

    class _FixedClock:
        def now(self) -> datetime:
            return frozen

    mem_db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        mig = Migration(name="m_clock", up=_noop)
        statuses = await Migrator(mem_db, (mig,), clock=_FixedClock()).run()
        assert statuses == ["m_clock"]
        row = await mem_db.table("migrations").where("name", "m_clock").first()
        assert row is not None and "2026-07-01" in str(row["ran_at"])
    finally:
        await mem_db.close()


def test_no_global_alembic_op_or_sqlalchemy_orm_imports() -> None:
    src_root = Path(__file__).resolve().parents[2] / "packages" / "karu" / "src" / "karu"
    forbidden: list[str] = []
    for path in sorted(src_root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "alembic.op" or alias.name.startswith("sqlalchemy.orm"):
                        forbidden.append(f"{path}:{node.lineno}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if mod == "alembic.op" or mod.startswith("sqlalchemy.orm"):
                    forbidden.append(f"{path}:{node.lineno}: from {mod} import ...")
                if mod == "alembic" and any(a.name == "op" for a in node.names):
                    forbidden.append(f"{path}:{node.lineno}: from alembic import op")
    assert forbidden == [], f"Forbidden imports detected: {forbidden}"
