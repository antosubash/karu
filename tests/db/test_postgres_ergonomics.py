"""Regression tests for Karu v0.1.0 DX issues from karu-wiki-pg (WIKI-001..WIKI-014)."""

from __future__ import annotations

import asyncio
import io
import shutil
import subprocess
import warnings
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from rich.console import Console as RichConsole
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

import karu
from karu import App, Options, current_app, orm, queue, require_app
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
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# WIKI-003: SessionGuard._verify_credentials raises TypeError for bad user model
# ---------------------------------------------------------------------------


class _Base(orm.Model, DeclarativeBase):
    pass


class _NonAuthUser(_Base):
    __tablename__ = "non_auth_users"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    email: Mapped[str] = mapped_column(default="")
    password: Mapped[str] = mapped_column(default="")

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
        stored_user = _NonAuthUser(email="alice@example.com", password=pw_hash)
        async with db.session() as session:
            session.add(stored_user)

        with pytest.raises(TypeError, match="must implement Authenticatable"):
            ModelUsers(cast(Any, _NonAuthUser), db=db)

        class _NonAuthProvider:
            async def find_by_id(self, user_id: int | str) -> Any:
                return stored_user if str(user_id) == str(stored_user.id) else None

            async def find_by_email(self, email: str) -> Any:
                return stored_user if email == "alice@example.com" else None

            async def update_remember_token(self, user: Any, raw_token: str | None) -> None:
                del user, raw_token

            async def update_password(
                self, user: Any, hashed_password: str, *, verified: str | None = None
            ) -> bool:
                del user, hashed_password, verified
                return False

        guard = SessionGuard(cast(Any, _NonAuthProvider()), hasher=hasher)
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
