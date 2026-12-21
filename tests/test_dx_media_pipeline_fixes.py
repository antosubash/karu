"""Regression tests for Karu v0.1.0 DX issues from karu-media-pipeline (MEDIA-001..007)."""

from __future__ import annotations

import dataclasses
import importlib.util
import io
import json
import shutil
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from rich.console import Console as RichConsole

from karu import Options, Routes
from karu._internal.clock import FrozenClock
from karu._internal.scope import enter_unit
from karu.cache import CacheManager, MemoryStore
from karu.cache.commands import CacheClearCommand, CachePruneCommand
from karu.config.env import Env, read_testing_env
from karu.console.builtin import RouteListCommand
from karu.console.command import ConsoleContext
from karu.console.runner import Console
from karu.docs import read_doc
from karu.migrate import Migration
from karu.migrate.commands import (
    MakeMigrationCommand,
    MigrateCommand,
    MigrateFreshCommand,
    MigrateStatusCommand,
    SchemaDumpCommand,
)
from karu.queue import (
    JobRegistry,
    JobReleasedError,
    MakeJobCommand,
    MemoryDriver,
    QueueClearCommand,
    QueueFailedCommand,
    QueueFlushCommand,
    QueueForgetCommand,
    QueueManager,
    QueueRetryCommand,
    QueueWorkCommand,
    job,
    job_options_of,
)
from karu.routing import Router
from karu.scaffold import scaffold_app
from karu.scaffold._api_template import API_TEMPLATE_FILES
from karu.scaffold._ssr_template import SSR_TEMPLATE_FILES
from karu.schedule.commands import ScheduleListCommand, ScheduleRunCommand, ScheduleWorkCommand
from karu.schema import Schema
from karu.testing import TestClient
from karu.web import Request, Response
from karu.web.response import json as json_response


def _console_ctx(
    app: Any, args: tuple[str, ...] = (), *, width: int = 120
) -> tuple[ConsoleContext, io.StringIO]:
    buf = io.StringIO()
    ctx = ConsoleContext(
        app=app,
        args=args,
        console=RichConsole(file=buf, width=width, force_terminal=False, no_color=True),
    )
    return ctx, buf


# ---------------------------------------------------------------------------
# MEDIA-001: make:job uses @job(queue="default") and passes Ruff RET501
# ---------------------------------------------------------------------------


async def test_media001_make_job_template_clean_and_no_queue_field(tmp_path: Path) -> None:
    ctx, _ = _console_ctx(None, ("SampleTranscodeJob", "--dir", str(tmp_path)))
    assert await MakeJobCommand().handle(ctx) == 0

    generated = tmp_path / "sample_transcode_job.py"
    assert generated.is_file()
    source = generated.read_text(encoding="utf-8")
    assert '@job(queue="default")' in source
    assert 'queue: str = "default"' not in source
    assert "return None" not in source

    spec = importlib.util.spec_from_file_location("test_media001_job", generated)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    job_cls = mod.SampleTranscodeJob

    assert dataclasses.fields(job_cls) == ()
    instance = job_cls()
    assert job_options_of(instance)["queue"] == "default"

    registry = JobRegistry()
    registry.register(job_cls)
    _name, payload = registry.serialize(instance)
    assert payload == {}

    ruff_bin = shutil.which("ruff")
    if ruff_bin is not None:
        proc = subprocess.run(  # noqa: S603
            [ruff_bin, "check", "--select", "E,F,I,RET501,PIE790,PLR1711", str(generated)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr


# ---------------------------------------------------------------------------
# MEDIA-002: Built-in queue/cache/migrate/schedule commands expose usage
# ---------------------------------------------------------------------------


async def test_media002_builtin_commands_expose_usage_in_help() -> None:
    commands = (
        QueueWorkCommand(),
        QueueFailedCommand(),
        QueueRetryCommand(),
        QueueForgetCommand(),
        QueueFlushCommand(),
        QueueClearCommand(),
        MakeJobCommand(),
        CacheClearCommand(),
        CachePruneCommand(),
        MigrateCommand(),
        MigrateFreshCommand(),
        MigrateStatusCommand(),
        MakeMigrationCommand(),
        SchemaDumpCommand(),
        ScheduleRunCommand(),
        ScheduleWorkCommand(),
        ScheduleListCommand(),
    )
    for cmd in commands:
        assert isinstance(cmd.usage, str) and cmd.usage.startswith(cmd.name)

    buf = io.StringIO()
    cli = Console(
        app=None,
        defaults=commands,
        console=RichConsole(file=buf, width=160, force_terminal=False, no_color=True),
    )
    expected_snippets = {
        "queue:work": (
            "--queue",
            "--connection",
            "--max-jobs",
            "--concurrency",
            "--once",
            "--stop-when-empty",
        ),
        "queue:failed": ("--connection", "--json"),
        "queue:retry": ("<uuid|all>", "--connection"),
        "queue:clear": ("--queue", "--force"),
        "make:job": ("<Name>", "--dir"),
        "cache:prune": ("[store]",),
        "migrate:status": ("--json",),
        "migrate:fresh": ("--force",),
        "schedule:work": ("--interval",),
        "schedule:list": ("--json",),
    }
    for name, tokens in expected_snippets.items():
        buf.seek(0)
        buf.truncate(0)
        assert await cli.arun([name, "--help"]) == 0
        out = buf.getvalue()
        assert "Usage:" in out
        for tok in tokens:
            assert tok in out, f"Expected {tok!r} in {name} --help output: {out!r}"


# ---------------------------------------------------------------------------
# MEDIA-003: queue:work reports released_count and execute_envelope logs events
# ---------------------------------------------------------------------------


async def test_media003_queue_work_released_count_and_logging() -> None:
    logged: list[tuple[str, str, dict[str, Any]]] = []

    class _SpyLogger:
        def debug(self, event: str, **kw: Any) -> None:
            logged.append(("debug", event, kw))

        def warning(self, event: str, **kw: Any) -> None:
            logged.append(("warning", event, kw))

    class _AppStub:
        logger = _SpyLogger()

        def __init__(self, q: QueueManager) -> None:
            self.queue = q

    @job(tries=2, backoff=(0.0,))
    @dataclass(slots=True)
    class FlakyJob:
        mode: str

        async def handle(self) -> None:
            if self.mode == "release":
                raise JobReleasedError(delay=0.0)
            if self.mode == "fail":
                raise RuntimeError("transient boom")

    drv = MemoryDriver()
    mgr = QueueManager({"memory": drv}, default="memory")
    mgr.register_job(FlakyJob)
    app = _AppStub(mgr)
    mgr.app = app

    # 1 succeeded, 1 released (no failures -> INFO with released count)
    await mgr.dispatch(FlakyJob("ok"))
    await mgr.dispatch(FlakyJob("release"))
    ctx1, buf1 = _console_ctx(app, ("--max-jobs=2",))
    assert await QueueWorkCommand().handle(ctx1) == 0
    assert "INFO" in buf1.getvalue()
    assert "Processed 1 job(s), 1 released." in buf1.getvalue()
    assert any(lvl == "debug" and ev == "queue.job.released" for lvl, ev, _ in logged)

    # Clear released job and run mixed: 1 ok, 1 released, 1 retrying-then-failed
    await drv.clear("default")
    logged.clear()
    await mgr.dispatch(FlakyJob("fail"))
    ctx2, buf2 = _console_ctx(app, ("--once",))
    assert await QueueWorkCommand().handle(ctx2) == 0
    assert "INFO Processed 0 job(s), 1 released." in buf2.getvalue()
    assert any(
        lvl == "warning" and ev == "queue.job.retrying" and "transient boom" in kw.get("error", "")
        for lvl, ev, kw in logged
    )

    # Attempt 2 of 2 exhausts tries and logs queue.job.failed
    logged.clear()
    await mgr.dispatch(FlakyJob("ok"))
    await mgr.dispatch(FlakyJob("release"))
    ctx3, buf3 = _console_ctx(app, ("--max-jobs=3",))
    assert await QueueWorkCommand().handle(ctx3) == 0
    out3 = buf3.getvalue()
    assert "WARN" in out3
    assert "Processed 1 job(s), 1 released, 1 failed." in out3
    assert any(
        lvl == "warning" and ev == "queue.job.failed" and "transient boom" in kw.get("error", "")
        for lvl, ev, kw in logged
    )


# ---------------------------------------------------------------------------
# MEDIA-004: migrate:status avoids name truncation and supports --json
# ---------------------------------------------------------------------------


async def test_media004_migrate_status_no_wrap_and_json(tmp_path: Path) -> None:
    long_name = "2026_12_20_000001_create_media_pipeline_transcode_jobs_table"

    async def _up(s: Schema) -> None:
        await s.create("media_jobs", lambda t: (t.id(), t.string("status", 20)))

    db_file = tmp_path / "media.db"
    env = Env(
        read_testing_env({"DB_URL": f"sqlite+aiosqlite:///{db_file}"}).as_dict(), root=tmp_path
    )
    opts = Options(env=env, migrations=(Migration(name=long_name, up=_up),))

    async with TestClient(opts) as client:
        ctx_tbl, buf_tbl = _console_ctx(client.app, width=80)
        assert await MigrateStatusCommand().handle(ctx_tbl) == 0
        assert long_name in buf_tbl.getvalue()

        ctx_j1, buf_j1 = _console_ctx(client.app, ("--json",))
        assert await MigrateStatusCommand().handle(ctx_j1) == 0
        pending = json.loads(buf_j1.getvalue())
        assert pending == [
            {
                "migration": long_name,
                "status": "Pending",
                "ran": False,
                "batch": None,
                "ran_at": None,
            }
        ]

        ctx_mig, _ = _console_ctx(client.app)
        assert await MigrateCommand().handle(ctx_mig) == 0

        ctx_j2, buf_j2 = _console_ctx(client.app, ("--json",))
        assert await MigrateStatusCommand().handle(ctx_j2) == 0
        ran = json.loads(buf_j2.getvalue())
        assert len(ran) == 1
        assert ran[0]["migration"] == long_name
        assert ran[0]["status"] == "Ran"
        assert ran[0]["ran"] is True
        assert ran[0]["batch"] == 1
        assert isinstance(ran[0]["ran_at"], str) and ran[0]["ran_at"]


# ---------------------------------------------------------------------------
# MEDIA-005: route:list --json emits middleware_count as int
# ---------------------------------------------------------------------------


async def test_media005_route_list_json_middleware_count_int() -> None:
    def _api(router: Router) -> None:
        async def ping(r: Request) -> Response:
            del r
            return json_response({"ok": True})

        router.get("/ping", ping).name("api.ping")

    opts = Options(routes=Routes(api=_api))
    async with TestClient(opts) as client:
        ctx, buf = _console_ctx(client.app, ("--json",))
        assert await RouteListCommand().handle(ctx) == 0
        data: list[dict[str, Any]] = json.loads(buf.getvalue())
        assert data
        for row in data:
            assert type(row["middleware_count"]) is int


# ---------------------------------------------------------------------------
# MEDIA-006: MemoRepository parity methods (has, many, prune, locks)
# ---------------------------------------------------------------------------


async def test_media006_memo_repository_parity_methods() -> None:
    clock = FrozenClock(datetime(2026, 1, 1, tzinfo=UTC))
    base_store = MemoryStore(clock=clock)
    mgr = CacheManager({"default": base_store}, clock=clock)
    memo = mgr.memo(max_entries=16)

    class _CountingStore:
        def __init__(self, inner: MemoryStore) -> None:
            self._inner = inner
            self.gets = 0
            self.many_calls: list[list[str]] = []

        async def get(self, key: str, default: Any = None) -> Any:
            self.gets += 1
            return await self._inner.get(key, default)

        async def many(self, keys: list[str]) -> dict[str, Any]:
            self.many_calls.append(list(keys))
            return await self._inner.many(keys)

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

    counting = _CountingStore(base_store)
    mgr_c = CacheManager({"default": counting}, clock=clock)
    memo_c = mgr_c.memo(max_entries=16)

    class _DummyApp:
        def __init__(self) -> None:
            self.clock = clock

    async with enter_unit(_DummyApp()):
        # has() negative-caches misses and distinguishes stored None
        assert not await memo_c.has("absent")
        assert counting.gets == 1
        assert not await memo_c.has("absent")
        assert counting.gets == 1

        assert await memo_c.put("null_val", None, ttl=60)
        assert await memo_c.has("null_val") is True

        # many() hits LRU and skips absent None memoization
        await base_store.put_many({"a": 1, "b": 2}, ttl=60)
        assert await memo_c.get("a") == 1
        res = await memo_c.many(["a", "b", "missing"])
        assert res == {"a": 1, "b": 2, "missing": None}
        assert counting.many_calls == [["b", "missing"]]
        assert await memo_c.has("b") is True

        # prune() delegates and clears stale expired keys from LRU
        await memo.put("exp", "old", ttl=1)
        clock.travel(timedelta(seconds=2))
        assert await memo.prune() >= 1
        assert await memo.get("exp") is None

        # Locks delegate cleanly
        lock1 = memo.lock("job-lock", seconds=10.0)
        assert await lock1.acquire()
        lock2 = memo.lock("job-lock", seconds=10.0)
        assert not await lock2.acquire()
        restored = memo.restore_lock("job-lock", lock1.owner, seconds=10.0)
        assert await restored.release()
        assert await lock2.acquire()
        await memo.force_release_lock("job-lock")
        assert await lock1.acquire()
        assert await lock1.release()

    await mgr.close()
    await mgr_c.close()


# ---------------------------------------------------------------------------
# MEDIA-007: Config.database docs clarity and scaffold README migrate-first order
# ---------------------------------------------------------------------------


def test_media007_docs_and_scaffold_readme_order(tmp_path: Path) -> None:
    assert "cfg.database" in (Options.__doc__ or "")
    assert "cfg.database" in read_doc("structure-and-config.md")
    assert "cfg.database" in read_doc("database-and-migrations.md")

    for readme in (API_TEMPLATE_FILES["README.md"], SSR_TEMPLATE_FILES["README.md"]):
        assert readme.index("main.py migrate") < readme.index("main.py serve")

    repo_root = Path(__file__).resolve().parent.parent
    starter_readme = (
        repo_root / "packages" / "karu" / "src" / "karu" / "_starter_template" / "README.md"
    ).read_text(encoding="utf-8")
    assert starter_readme.index("main.py migrate") < starter_readme.index("main.py serve")

    target = scaffold_app("media_check", dest_dir=tmp_path, api=True)
    assert '__all__ = ["APP_ROOT", "create_options"]' in (
        target / "app" / "bootstrap.py"
    ).read_text(encoding="utf-8")
    assert '__all__ = ["register_api"]' in (target / "app" / "routes.py").read_text(
        encoding="utf-8"
    )
