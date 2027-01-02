"""Regression tests for Karu v0.1.0 DX issues from karu-ops-api (API-001..API-015)."""

from __future__ import annotations

import io
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx2
import pytest
from click.testing import CliRunner
from rich.console import Console as RichConsole

from karu import App, Options, Routes
from karu._internal.errors import StartupError
from karu.cli import main as karu_cli_main
from karu.config.env import Env, read_testing_env
from karu.config.models import LogConfig, from_env
from karu.console import parse_params
from karu.console.builtin import RouteListCommand
from karu.console.command import ConsoleContext
from karu.db.engine import create_async_db_engine
from karu.httpclient.response import HttpResponse
from karu.log.logger import create_logger
from karu.middleware import Next
from karu.queue import (
    MemoryDriver,
    QueueFailedCommand,
    QueueManager,
    QueueWorkCommand,
    Worker,
    job,
)
from karu.routing import Router
from karu.scaffold import scaffold_app
from karu.schedule import Schedule
from karu.schedule.commands import ScheduleListCommand
from karu.testing import HttpFake, RefreshDatabase, TestClient
from karu.web import Request, Response
from karu.web.response import json_response

# ---------------------------------------------------------------------------
# API-001: `karu new <name> --api` headless pure-Python scaffold
# ---------------------------------------------------------------------------


def test_scaffold_api_mode_and_cli_flag(tmp_path: Path) -> None:
    target = scaffold_app("ops_api", dest_dir=tmp_path, api=True)
    assert (target / "pyproject.toml").is_file()
    assert (target / "main.py").is_file()
    assert (target / ".env").is_file()
    assert (target / ".env.example").is_file()
    assert (target / "app" / "bootstrap.py").is_file()
    assert (target / "app" / "routes" / "api.py").is_file()
    assert (target / "tests" / "feature" / "test_ping.py").is_file()
    assert not (target / "package.json").exists()
    assert not (target / "vite.config.ts").exists()
    assert not (target / "tsconfig.json").exists()
    assert not (target / "resources").exists()

    pyproject = (target / "pyproject.toml").read_text(encoding="utf-8")
    assert 'dependencies = ["karu[sqlite,schedule]"]' in pyproject
    assert 'pythonpath = ["."]' in pyproject
    assert "[tool.ruff]" in pyproject
    assert '__all__ = ["APP_ROOT", "create_app", "create_options"]' in (
        target / "app" / "bootstrap.py"
    ).read_text(encoding="utf-8")
    api_routes = (target / "app" / "routes" / "api.py").read_text(encoding="utf-8")
    assert "def register(router: Router, cfg: Config) -> None:" in api_routes
    readme = (target / "README.md").read_text(encoding="utf-8")
    assert "pnpm" not in readme

    runner = CliRunner()
    res = runner.invoke(karu_cli_main, ["new", "ops_cli", f"--dir={tmp_path}", "--api"])
    assert res.exit_code == 0, res.output
    assert "pnpm" not in res.output
    assert not (tmp_path / "ops_cli" / "package.json").exists()
    assert (tmp_path / "ops_cli" / "main.py").is_file()


# ---------------------------------------------------------------------------
# API-002: Unmatched 404/405 under /api/* return JSON regardless of Accept
# ---------------------------------------------------------------------------


async def test_unmatched_api_errors_return_json() -> None:
    def _api(router: Router) -> None:
        async def ping(request: Request) -> Response:
            del request
            return json_response({"ok": True})

        router.get("/ping", ping).name("api.ping")

    def _web(router: Router) -> None:
        async def home(request: Request) -> Response:
            del request
            return json_response({"home": True})

        router.get("/", home).name("home")

    opts = Options(routes=Routes(web=_web, api=_api))
    async with TestClient(opts) as client:
        for accept in ("", "*/*", "text/html"):
            headers = {"Accept": accept} if accept else {}
            r404 = await client.get("/api/does-not-exist", headers=headers)
            r404.assert_status(404)
            assert "application/json" in r404.headers.get("content-type", "")
            assert r404.json()["message"] == "Not Found"

            r405 = await client.post("/api/ping", headers=headers)
            r405.assert_status(405)
            assert "application/json" in r405.headers.get("content-type", "")
            assert r405.json()["message"] == "Method Not Allowed"

        # Web unmatched 404 with Accept: text/html still renders HTML.
        web_404 = await client.get("/missing-page", headers={"Accept": "text/html"})
        web_404.assert_status(404)
        assert "text/html" in web_404.headers.get("content-type", "")


# ---------------------------------------------------------------------------
# API-003: Chain.dispatch() & PendingBatch.dispatch() support after_commit=
# ---------------------------------------------------------------------------


async def test_chain_and_batch_after_commit_override(tmp_path: Path) -> None:
    ran: list[str] = []

    @job(after_commit=True)
    @dataclass(slots=True)
    class DeferredStep:
        label: str

        async def handle(self) -> None:
            ran.append(self.label)

    drv = MemoryDriver()
    db_path = tmp_path / "chain_api003.sqlite"
    opts = Options(
        env=read_testing_env(
            {"DB_URL": f"sqlite+aiosqlite:///{db_path}", "QUEUE_DRIVER": "memory"}
        ),
        jobs=(DeferredStep,),
        queue_connections={"memory": drv},
    )
    app = App(opts)
    try:
        async with TestClient(app) as client, RefreshDatabase(client):
            # Default after_commit=True while only the RefreshDatabase test transaction is
            # open dispatches immediately (as production does with no open transaction).
            immediate = await client.app.queue.chain([DeferredStep("deferred")]).dispatch()
            assert immediate is not None
            assert await drv.size("default") == 1
            assert await Worker(client.app.queue, stop_when_empty=True).run() == 1
            ran.clear()

            # Explicit after_commit=False dispatches immediately.
            env = await client.app.queue.chain([DeferredStep("a"), DeferredStep("b")]).dispatch(
                after_commit=False
            )
            assert env is not None
            assert await drv.size("default") == 1
            processed = await Worker(client.app.queue, stop_when_empty=True).run()
            assert processed == 2
            assert ran == ["a", "b"]

            # Batch also supports after_commit=False inside RefreshDatabase.
            batch = await client.app.queue.batch([DeferredStep("c")]).dispatch(after_commit=False)
            assert batch.total_jobs == 1
            assert await drv.size("default") == 1
            processed_b = await Worker(client.app.queue, stop_when_empty=True).run()
            assert processed_b == 1
            assert ran == ["a", "b", "c"]
    finally:
        await app.close()


# ---------------------------------------------------------------------------
# API-004: LOG_FORMAT=json|console and LOG_ACCESS_LEVEL=info|debug|off
# ---------------------------------------------------------------------------


async def test_log_format_and_access_level() -> None:
    from dataclasses import replace

    base_cfg = from_env(Env({"APP_ENV": "production", "LOG_LEVEL": "INFO"}))
    cfg = replace(base_cfg, log=replace(base_cfg.log, format="json", access_level="info"))
    assert cfg.log.format == "json"
    assert cfg.log.access_level == "info"

    buf = io.StringIO()
    logger = create_logger(cfg.log, env=cfg.app.env, stream=buf)

    def _api(router: Router) -> None:
        async def ping(request: Request) -> Response:
            del request
            return json_response({"ok": True})

        router.get("/ping", ping)

    opts = Options(config=cfg, logger=logger, routes=Routes(api=_api))
    async with TestClient(opts) as client:
        (await client.get("/api/ping")).assert_ok()

    line = buf.getvalue().strip()
    assert line
    parsed = json.loads(line)
    assert parsed["event"] == "http.request"
    assert parsed["level"] == "info"
    assert parsed["path"] == "/api/ping"
    assert parsed["status"] == 200

    # access_level="off" suppresses access logs completely.
    off_buf = io.StringIO()
    off_base = from_env(Env({"APP_ENV": "local", "LOG_LEVEL": "INFO"}))
    off_cfg = replace(off_base, log=replace(off_base.log, format="console", access_level="off"))
    off_logger = create_logger(off_cfg.log, env="local", stream=off_buf)
    opts_off = Options(config=off_cfg, logger=off_logger, routes=Routes(api=_api))
    async with TestClient(opts_off) as client:
        (await client.get("/api/ping")).assert_ok()
    assert off_buf.getvalue() == ""

    # Default LogConfig keeps empty auto fields.
    assert LogConfig().format == ""
    assert LogConfig().access_level == ""


# ---------------------------------------------------------------------------
# API-005: Auto-create parent directory for file-based SQLite URLs
# ---------------------------------------------------------------------------


async def test_sqlite_creates_missing_parent_directory(tmp_path: Path) -> None:
    nested_db = tmp_path / "deep" / "nested" / "ops.db"
    assert not nested_db.parent.exists()
    engine, dialect = create_async_db_engine(f"sqlite+aiosqlite:///{nested_db}")
    try:
        assert dialect == "sqlite"
        assert nested_db.parent.is_dir()
        async with engine.connect() as conn:
            res = await conn.exec_driver_sql("SELECT 1")
            assert res.scalar() == 1
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# API-006 & API-011: queue:failed rich columns/--json & queue:work --stop-when-empty
# ---------------------------------------------------------------------------


async def test_queue_failed_and_stop_when_empty() -> None:
    seen: list[int] = []

    @job(tries=1)
    @dataclass(slots=True)
    class OpsJob:
        item: int
        boom: bool = False

        async def handle(self) -> None:
            if self.boom:
                raise RuntimeError("webhook delivery failed\nsecond line ignored")
            seen.append(self.item)

    drv = MemoryDriver()
    mgr = QueueManager({"memory": drv}, default="memory")
    mgr.register_job(OpsJob)

    class _AppStub:
        queue = mgr
        options = Options()

    app = _AppStub()
    await mgr.dispatch(OpsJob(1))
    await mgr.dispatch(OpsJob(2))
    await mgr.dispatch(OpsJob(3, boom=True))

    work_buf = io.StringIO()
    work_ctx = ConsoleContext(
        app=app,
        params=parse_params(QueueWorkCommand(), ("--stop-when-empty",)),
        console=RichConsole(file=work_buf, force_terminal=False, no_color=True),
    )
    assert await QueueWorkCommand().handle(work_ctx) == 0
    assert seen == [1, 2]
    assert "WARN" in work_buf.getvalue()
    assert "Processed 2 job(s), 1 failed." in work_buf.getvalue()
    assert await drv.size("default") == 0

    # Table output includes UUID, Job name, exception summary, and timestamp.
    tbl_buf = io.StringIO()
    tbl_ctx = ConsoleContext(
        app=app,
        console=RichConsole(file=tbl_buf, width=160, force_terminal=False, no_color=True),
        params=parse_params(QueueFailedCommand()),
    )
    assert await QueueFailedCommand().handle(tbl_ctx) == 0
    tbl_out = tbl_buf.getvalue()
    failed = await drv.failed_jobs()
    assert len(failed) == 1
    assert failed[0]["uuid"] in tbl_out
    assert "OpsJob" in tbl_out
    assert "webhook delivery failed" in tbl_out
    assert "second line ignored" not in tbl_out
    assert "UTC" not in tbl_out and "Z" in tbl_out

    # --json output returns structured failure records.
    payload = await _failed_json(app)
    assert len(payload) == 1
    assert payload[0]["uuid"] == failed[0]["uuid"]
    assert payload[0]["job"].endswith("OpsJob")
    assert payload[0]["exception"] == "RuntimeError: webhook delivery failed"
    assert payload[0]["failed_at"].endswith("Z")


async def _failed_json(app: Any) -> Any:
    json_buf = io.StringIO()
    json_ctx = ConsoleContext(
        app=app,
        params=parse_params(QueueFailedCommand(), ("--json",)),
        console=RichConsole(file=json_buf, force_terminal=False, no_color=True),
    )
    assert await QueueFailedCommand().handle(json_ctx) == 0
    return json.loads(json_buf.getvalue())


async def test_queue_failed_json_on_non_failer_driver() -> None:
    """queue:failed --json emits [] on sync / non-Failer drivers instead of plain text."""
    from karu.queue import SyncDriver

    mgr = QueueManager({}, default="sync")
    mgr.register_driver("sync", SyncDriver(mgr))

    class _AppStub:
        queue = mgr
        options = Options()

    app = _AppStub()
    assert await _failed_json(app) == []

    plain_buf = io.StringIO()
    plain_ctx = ConsoleContext(
        app=app,
        params=parse_params(QueueFailedCommand(), ()),
        console=RichConsole(file=plain_buf, force_terminal=False, no_color=True),
    )
    assert await QueueFailedCommand().handle(plain_ctx) == 0
    assert "does not store failed jobs" in plain_buf.getvalue()


# ---------------------------------------------------------------------------
# API-008: HttpResponse.status_code alias & HttpFake.response(text=...)
# ---------------------------------------------------------------------------


def test_http_response_status_code_and_fake_text_kwarg() -> None:
    raw = HttpFake.response(text="boom", status=502, headers={"X-Test": "1"})
    assert isinstance(raw, httpx2.Response)
    wrapped = HttpResponse(raw)
    assert wrapped.status == 502
    assert wrapped.status_code == 502
    assert wrapped.text == "boom"

    with pytest.raises(ValueError, match="either 'body' or 'text'"):
        HttpFake.response("both", text="also")


# ---------------------------------------------------------------------------
# API-009: StartupError preserves top frame file:line
# ---------------------------------------------------------------------------


def test_startup_error_preserves_location() -> None:
    def _bad_route_hook() -> None:
        raise AttributeError("'RouteGroup' object has no attribute 'get'")

    try:
        _bad_route_hook()
    except AttributeError as exc:
        err = StartupError([exc])

    msg = str(err)
    assert "AttributeError: 'RouteGroup' object has no attribute 'get'" in msg
    assert "test_api_ergonomics.py:" in msg
    assert "in _bad_route_hook" in msg


# ---------------------------------------------------------------------------
# API-012: Next re-exported from karu.middleware
# ---------------------------------------------------------------------------


def test_next_exported_from_middleware() -> None:
    import karu.middleware as km
    from karu.middleware.base import Next as BaseNext

    assert Next is BaseNext
    assert "Next" in km.__all__


# ---------------------------------------------------------------------------
# API-014: route:list and schedule:list avoid ellipsis truncation & support --json
# ---------------------------------------------------------------------------


async def test_route_and_schedule_list_no_truncation_and_json() -> None:
    def _api(router: Router) -> None:
        async def ack(request: Request) -> Response:
            del request
            return json_response({"ok": True})

        router.post("/monitors/{id}/incidents/{incident_id}/acknowledge", ack).name(
            "incidents.acknowledge.very_long_name"
        )

    def _define_schedule(s: Schedule) -> None:
        s.call(lambda: None).cron("0 8 * * *").name("ops-daily-digest-notification")

    opts = Options(routes=Routes(api=_api), schedule=_define_schedule)
    async with TestClient(opts) as client:
        route_buf = io.StringIO()
        route_ctx = ConsoleContext(
            app=client.app,
            console=RichConsole(file=route_buf, width=80, force_terminal=False, no_color=True),
            params=parse_params(RouteListCommand()),
        )
        assert await RouteListCommand().handle(route_ctx) == 0
        route_out = route_buf.getvalue()
        assert "incidents.acknowledge.very_long_name" in route_out
        assert "/api/monitors/{id}/incidents/{incident_id}/acknowledge" in route_out

        route_json_buf = io.StringIO()
        route_json_ctx = ConsoleContext(
            app=client.app,
            params=parse_params(RouteListCommand(), ("--json",)),
            console=RichConsole(file=route_json_buf, force_terminal=False, no_color=True),
        )
        assert await RouteListCommand().handle(route_json_ctx) == 0
        routes_data: list[dict[str, Any]] = json.loads(route_json_buf.getvalue())
        assert any(
            row["name"] == "incidents.acknowledge.very_long_name"
            and row["uri"] == "/api/monitors/{id}/incidents/{incident_id}/acknowledge"
            for row in routes_data
        )

        sched_buf = io.StringIO()
        sched_ctx = ConsoleContext(
            app=client.app,
            console=RichConsole(file=sched_buf, width=80, force_terminal=False, no_color=True),
            params=parse_params(ScheduleListCommand()),
        )
        assert await ScheduleListCommand().handle(sched_ctx) == 0
        sched_out = sched_buf.getvalue()
        assert "ops-daily-digest-notification" in sched_out

        sched_json_buf = io.StringIO()
        sched_json_ctx = ConsoleContext(
            app=client.app,
            params=parse_params(ScheduleListCommand(), ("--json",)),
            console=RichConsole(file=sched_json_buf, force_terminal=False, no_color=True),
        )
        assert await ScheduleListCommand().handle(sched_json_ctx) == 0
        sched_data: list[dict[str, Any]] = json.loads(sched_json_buf.getvalue())
        assert len(sched_data) == 1
        assert sched_data[0]["name"] == "ops-daily-digest-notification"
        assert "T" in sched_data[0]["next_due"]


async def test_storage_disk_scope_facade_and_web_uploadfile_export() -> None:
    from starlette.datastructures import UploadFile as StarletteUploadFile

    import karu.storage as storage
    from karu._internal.errors import ScopeError
    from karu.storage import MemoryDisk
    from karu.web import UploadFile

    assert UploadFile is StarletteUploadFile

    with pytest.raises(ScopeError):
        storage.disk()

    default_disk = MemoryDisk()
    exports_disk = MemoryDisk()
    opts = Options(
        env=read_testing_env(),
        disks={"local": default_disk, "exports": exports_disk},
    )
    async with TestClient(opts) as client, client.scope():
        assert storage.disk() is default_disk
        assert storage.disk("exports") is exports_disk
        await storage.disk("exports").put("report.txt", b"hello")
        assert await exports_disk.get("report.txt") == b"hello"
