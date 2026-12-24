"""Model, validation, queue, storage, console, and fs regression tests."""

from __future__ import annotations

import io
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from pydantic import MISSING
from rich.console import Console as RichConsole

from karu import App, Options
from karu._internal.fs import atomic_write, read_nofollow
from karu.config.env import read_testing_env
from karu.console.command import ConsoleContext
from karu.migrate import Migration
from karu.queue import DatabaseDriver, MemoryDriver, QueueManager, create_queue_tables, job
from karu.storage.path_safety import filter_listed_keys
from karu.validation import FieldRule, ValidationError, validate


async def test_validation_empty_dict_and_json_preserve_defaults() -> None:
    @dataclass
    class Form:
        color: str = "teal"
        note: str | MISSING = MISSING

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
