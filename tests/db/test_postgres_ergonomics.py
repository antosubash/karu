"""Regression tests for Karu v0.1.0 DX issues from karu-wiki-pg (WIKI-001..WIKI-014)."""

from __future__ import annotations

import asyncio
import io
import shutil
import subprocess
import warnings
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Any, ClassVar, cast

import pytest
from rich.console import Console as RichConsole

import karu
from karu import App, Options, current_app, model, queue, require_app
from karu._internal.errors import ScopeError
from karu._internal.json import SecretStr
from karu.auth import ModelUsers, SessionGuard
from karu.config import DatabaseConfig, HashingConfig
from karu.config.env import read_testing_env
from karu.console import parse_params
from karu.console.command import ConsoleContext
from karu.db import open_db
from karu.hash import Hasher
from karu.queue import MemoryDriver, QueueManager, QueueWorkCommand, Worker, job
from karu.scaffold import scaffold_app
from karu.storage import S3Config, S3Disk
from karu.testing import TestClient

# ---------------------------------------------------------------------------
# Module-level forward-ref & self-ref models (WIKI-002)
# ---------------------------------------------------------------------------


@model.dataclass(table="wiki_workspaces")
class WikiWorkspace(model.Model):
    id: Annotated[int | None, model.pk()] = None
    name: str = ""
    pages: Annotated[list[WikiPage], model.HasMany(foreign_key="workspace_id")] = field(
        default_factory=list, init=False, repr=False
    )


@model.dataclass(table="wiki_pages")
class WikiPage(model.Model):
    id: Annotated[int | None, model.pk()] = None
    workspace_id: int = 0
    parent_id: int | None = None
    title: str = ""
    workspace: Annotated[WikiWorkspace | None, model.BelongsTo(foreign_key="workspace_id")] = field(
        default=None, init=False, repr=False
    )
    parent: Annotated[WikiPage | None, model.BelongsTo(foreign_key="parent_id")] = field(
        default=None, init=False, repr=False
    )
    children: Annotated[list[WikiPage], model.HasMany(foreign_key="parent_id")] = field(
        default_factory=list, init=False, repr=False
    )


@model.dataclass(table="wiki_clients")
class WikiClient(model.Model):
    id: Annotated[int | None, model.pk()] = None
    name: str = ""
    invoices: Annotated[list[WikiInvoice], model.HasMany(foreign_key="client_id")] = field(
        default_factory=list, init=False, repr=False
    )


@model.dataclass(table="wiki_invoices")
class WikiInvoice(model.Model):
    id: Annotated[int | None, model.pk()] = None
    client_id: int = 0
    number: str = ""
    client: Annotated[WikiClient | None, model.BelongsTo(foreign_key="client_id")] = field(
        default=None, init=False, repr=False
    )


@model.dataclass(table="wiki_explicit_nodes")
class WikiExplicitNode(model.Model):
    id: Annotated[int | None, model.pk()] = None
    parent_id: int | None = None
    name: str = ""
    parent: Annotated[
        Any,
        model.BelongsTo(target="WikiExplicitNode", foreign_key="parent_id"),
    ] = field(default=None, init=False, repr=False)
    children: Annotated[
        Any,
        model.HasMany(target=lambda: WikiExplicitNode, foreign_key="parent_id"),
    ] = field(default_factory=list, init=False, repr=False)


# ---------------------------------------------------------------------------
# WIKI-001: Misplaced relation descriptors raise a clear TypeError
# ---------------------------------------------------------------------------


def test_classvar_and_bare_relation_descriptors_raise_type_error() -> None:
    with pytest.raises(TypeError, match="class attribute"):

        @model.dataclass(table="bad_pages_1")
        class BadPage1(model.Model):
            id: Annotated[int | None, model.pk()] = None
            tags: ClassVar[model.BelongsToMany] = model.BelongsToMany(table="page_tag")

    with pytest.raises(TypeError, match="class attribute"):

        @model.dataclass(table="bad_pages_2")
        class BadPage2(model.Model):
            id: Annotated[int | None, model.pk()] = None
            children = model.HasMany(foreign_key="parent_id")  # type: ignore[var-annotated]

    with pytest.raises(TypeError, match="ClassVar"):

        @model.dataclass(table="bad_pages_3")
        class BadPage3(model.Model):
            id: Annotated[int | None, model.pk()] = None
            tags: ClassVar[Annotated[list[WikiPage], model.HasMany(foreign_key="parent_id")]]


# ---------------------------------------------------------------------------
# WIKI-002: Forward-ref, self-ref, string target=, and callable target= load()
# ---------------------------------------------------------------------------


async def test_forward_and_self_ref_relations_load() -> None:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        await db.exec(
            "CREATE TABLE wiki_workspaces ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL)"
        )
        await db.exec(
            "CREATE TABLE wiki_pages ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "workspace_id INTEGER NOT NULL, "
            "parent_id INTEGER, "
            "title TEXT NOT NULL)"
        )
        await db.exec(
            "CREATE TABLE wiki_clients (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL)"
        )
        await db.exec(
            "CREATE TABLE wiki_invoices ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "client_id INTEGER NOT NULL, "
            "number TEXT NOT NULL)"
        )
        await db.exec(
            "CREATE TABLE wiki_explicit_nodes ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "parent_id INTEGER, "
            "name TEXT NOT NULL)"
        )

        ws = await model.create(WikiWorkspace, {"name": "Engineering"}, db=db)
        root = await model.create(WikiPage, {"workspace_id": ws.id, "title": "Root"}, db=db)
        child = await model.create(
            WikiPage, {"workspace_id": ws.id, "parent_id": root.id, "title": "Child"}, db=db
        )

        await model.load(ws, "pages", db=db)
        assert {p.title for p in ws.pages} == {"Root", "Child"}

        await model.load(root, "children", db=db)
        assert [c.title for c in root.children] == ["Child"]

        await model.load(child, "parent", db=db)
        assert child.parent is not None and child.parent.title == "Root"

        await model.load(child, "workspace", db=db)
        assert child.workspace is not None and child.workspace.name == "Engineering"

        cli = await model.create(WikiClient, {"name": "Acme"}, db=db)
        inv = await model.create(WikiInvoice, {"client_id": cli.id, "number": "INV-1"}, db=db)
        await model.load(cli, "invoices", db=db)
        assert [i.number for i in cli.invoices] == ["INV-1"]
        await model.load(inv, "client", db=db)
        assert inv.client is not None and inv.client.name == "Acme"

        n_root = await model.create(WikiExplicitNode, {"name": "N0"}, db=db)
        n_child = await model.create(
            WikiExplicitNode, {"parent_id": n_root.id, "name": "N1"}, db=db
        )
        await model.load(n_root, "children", db=db)
        assert [c.name for c in n_root.children] == ["N1"]
        await model.load(n_child, "parent", db=db)
        assert n_child.parent is not None and n_child.parent.name == "N0"
    finally:
        await db.close()


# ---------------------------------------------------------------------------
# WIKI-003: SessionGuard._verify_credentials raises TypeError for bad user model
# ---------------------------------------------------------------------------


@model.dataclass(table="non_auth_users")
class _NonAuthUser(model.Model):
    id: Annotated[int | None, model.pk()] = None
    email: str = ""
    password: str = ""

    def get_auth_id(self) -> int | None:
        return self.id


async def test_verify_credentials_raises_for_non_authenticatable() -> None:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        await db.exec(
            "CREATE TABLE non_auth_users ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL, password TEXT NOT NULL)"
        )
        hasher = Hasher(HashingConfig(time_cost=1, memory_cost=16384, parallelism=1))
        pw_hash = await hasher.make("secret123")
        await model.create(_NonAuthUser, {"email": "alice@example.com", "password": pw_hash}, db=db)
        guard = SessionGuard(cast(Any, ModelUsers(_NonAuthUser, db=db)), hasher=hasher)
        async with TestClient(Options(env=read_testing_env({}), db=db)) as client:
            assert await guard.validate("missing@example.com", "secret123") is False
            with pytest.raises(TypeError, match="must implement Authenticatable"):
                await guard.validate("alice@example.com", "secret123")
        del client
    finally:
        await db.close()


# ---------------------------------------------------------------------------
# WIKI-005: Public current_app() and require_app() exports
# ---------------------------------------------------------------------------


async def test_public_current_app_and_require_app() -> None:
    assert karu.current_app is current_app is queue.current_app
    assert karu.require_app is require_app is queue.require_app
    assert current_app() is None
    with pytest.raises(ScopeError):
        require_app("test_wiki005")

    seen: list[App] = []

    @job
    @dataclass(slots=True)
    class InspectAppJob:
        queue: str = "default"

        async def handle(self) -> None:
            app_obj = require_app("InspectAppJob")
            assert current_app() is app_obj
            seen.append(app_obj)

    app = App(Options(jobs=[InspectAppJob]))
    async with app:
        async with app.scope():
            assert current_app() is app
            assert require_app("scope") is app
        await app.queue.dispatch_sync(InspectAppJob())
    assert seen == [app]


# ---------------------------------------------------------------------------
# WIKI-007 & WIKI-014: S3Disk.temporary_url(filename=) warning & stat() CT
# ---------------------------------------------------------------------------


async def test_s3_disk_filename_warning_and_stat_content_type() -> None:
    requests: list[str] = []

    async def _serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Answer one HEAD request like an S3 server."""
        head = (await reader.readuntil(b"\r\n\r\n")).decode()
        requests.append(head.splitlines()[0])
        media_type = "application/vnd.karu+json" if "meta" in requests[-1] else ""
        extra = f"Content-Type: {media_type}\r\n" if media_type else ""
        writer.write(
            "HTTP/1.1 200 OK\r\nContent-Length: 12\r\nConnection: close\r\n"
            'Last-Modified: Sun, 20 Dec 2026 12:00:00 GMT\r\nETag: "abc"\r\n'
            f"{extra}\r\n".encode()
        )
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(_serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        disk = S3Disk(
            S3Config(
                bucket="karu-test",
                access_key_id="test",
                secret_access_key=SecretStr("test"),
                endpoint=f"http://127.0.0.1:{port}",
                allow_http=True,
            )
        )
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            req = disk.temporary_url("docs/a.pdf", timedelta(minutes=2), filename="custom.pdf")
        assert "docs/a.pdf?" in req.url
        assert any("filename=" in str(w.message) for w in caught)
        assert requests == []

        meta = await disk.stat("docs/meta.bin")
        assert requests == ["HEAD /karu-test/docs/meta.bin HTTP/1.1"]
        assert meta.content_type == "application/vnd.karu+json"
        assert meta.etag == '"abc"'

        fallback = await disk.stat("docs/plain.txt")
        assert fallback.content_type == "text/plain"


# ---------------------------------------------------------------------------
# WIKI-010: queue:work reports succeeded vs failed counts accurately
# ---------------------------------------------------------------------------


async def test_queue_work_reports_failed_count() -> None:
    @job(tries=1)
    @dataclass(slots=True)
    class FailingJob:
        queue: str = "default"

        async def handle(self) -> None:
            raise RuntimeError("boom")

    @job(tries=1)
    @dataclass(slots=True)
    class PassingJob:
        queue: str = "default"

        async def handle(self) -> None:
            return None

    app = App(Options(jobs=[FailingJob, PassingJob]))
    drv = MemoryDriver()
    manager = QueueManager({"memory": drv}, default="memory", registry=app.queue.registry, app=app)
    app._queue = manager

    await manager.dispatch(FailingJob(), connection="memory")
    buf = io.StringIO()
    ctx = ConsoleContext(
        app=app,
        console=RichConsole(file=buf, force_terminal=False, no_color=True),
        params=parse_params(QueueWorkCommand(), ("--once", "--connection=memory")),
    )
    assert await QueueWorkCommand().handle(ctx) == 0
    out = buf.getvalue()
    assert "WARN" in out
    assert "Processed 0 job(s), 1 failed." in out

    await manager.dispatch(PassingJob(), connection="memory")
    ok_buf = io.StringIO()
    ok_ctx = ConsoleContext(
        app=app,
        console=RichConsole(file=ok_buf, force_terminal=False, no_color=True),
        params=parse_params(QueueWorkCommand(), ("--once", "--connection=memory")),
    )
    assert await QueueWorkCommand().handle(ok_ctx) == 0
    assert "INFO Processed 1 job(s)." in ok_buf.getvalue()

    worker = Worker(manager, connection="memory", once=True)
    await manager.dispatch(FailingJob(), connection="memory")
    assert await worker.run() == 1
    assert worker.succeeded_count == 0
    assert worker.failed_count == 1


# ---------------------------------------------------------------------------
# WIKI-011 & WIKI-012: Scaffold dev deps, pytest loop scope, and ruff clean
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("api_mode", [False, True])
def test_scaffold_pyproject_and_ruff_clean(tmp_path: Path, api_mode: bool) -> None:
    slug = "wiki_api" if api_mode else "wiki_web"
    target = scaffold_app(slug, dest_dir=tmp_path, api=api_mode)
    pyproject = (target / "pyproject.toml").read_text(encoding="utf-8")
    assert "[dependency-groups]" in pyproject
    assert '"pytest>=8"' in pyproject
    assert '"pytest-asyncio>=0.24"' in pyproject
    assert '"ruff>=0.8"' in pyproject
    assert 'asyncio_default_fixture_loop_scope = "function"' in pyproject

    ruff_bin = shutil.which("ruff")
    if ruff_bin is not None:
        res = subprocess.run(  # noqa: S603
            [ruff_bin, "check", "."],
            cwd=target,
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode == 0, f"ruff check failed:\n{res.stdout}\n{res.stderr}"
