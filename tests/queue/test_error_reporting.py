"""NEW-1: queue error reports must reach the log (reserved structlog keys used to drop them)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

import structlog
from structlog.testing import LogCapture

from karu import Options
from karu._boot_runtime import AppErrorReporter
from karu.queue import (
    Batch,
    JobProcessing,
    MemoryBatchStore,
    MemoryDriver,
    QueueManager,
    Worker,
    job,
)


class _App:
    def __init__(self) -> None:
        self.options = Options()
        self.cap = LogCapture()
        self.logger = structlog.wrap_logger(None, processors=[self.cap])
        self.error_reporter = AppErrorReporter(self)


@job(name="r3.boom_then")
def boom_then(batch: Batch) -> None:
    raise RuntimeError("break-then")


@job(name="r3.step")
@dataclass
class Step:
    n: int

    async def handle(self) -> None:
        return None


def _mgr(app: _App, **kw: Any) -> QueueManager:
    mgr = QueueManager(drivers={"memory": MemoryDriver()}, default="memory", **kw)
    mgr.app = app
    mgr.register_job(Step)
    mgr.register_callback(boom_then)
    return mgr


def _errors(app: _App) -> list[dict[str, Any]]:
    return [dict(e) for e in app.cap.entries if e["event"] == "app.error"]


async def test_reporter_survives_reserved_context_keys() -> None:
    app = _App()
    await app.error_reporter.report(ValueError("x"), event="custom", error="e2", phase="p")
    (entry,) = _errors(app)
    assert entry["error"] == "x" and entry["ctx_event"] == "custom" and entry["phase"] == "p"


async def test_reporter_falls_back_to_stderr_when_logging_fails(capsys: Any) -> None:
    app = _App()

    def _boom(*a: Any, **k: Any) -> None:
        raise RuntimeError("sink down")

    app.logger = type("L", (), {"error": staticmethod(_boom)})()
    await app.error_reporter.report(ValueError("lost?"))
    assert "lost?" in capsys.readouterr().err


async def test_raising_batch_callback_is_logged() -> None:
    app = _App()
    mgr = _mgr(app, batches=MemoryBatchStore())
    await mgr.batch([Step(0)]).name(uuid.uuid4().hex).then(boom_then).dispatch()
    await Worker(mgr, stop_when_empty=True).run()
    entries = _errors(app)
    assert [e["phase"] for e in entries] == ["queue.callback.failed"]
    assert entries[0]["error"] == "break-then"


async def test_crashed_job_is_logged() -> None:
    app = _App()
    events: Any = type("Ev", (), {})()

    def _dispatch(event: Any) -> None:
        if isinstance(event, JobProcessing):
            raise RuntimeError("listener exploded")

    events.dispatch = _dispatch
    mgr = _mgr(app, events=events)
    await mgr.bulk([Step(0)])
    await Worker(mgr, stop_when_empty=True).run()
    phases = {e["phase"] for e in _errors(app)}
    assert "queue.worker.job_crashed" in phases


async def test_bookkeeping_failure_is_logged() -> None:
    app = _App()

    class _Locked(MemoryBatchStore):
        async def record_success(self, batch_id: str) -> Any:
            raise RuntimeError("database is locked")

    mgr = _mgr(app, batches=_Locked())
    await mgr.batch([Step(0)]).name(uuid.uuid4().hex).dispatch()
    await Worker(mgr, stop_when_empty=True).run()
    entries = _errors(app)
    assert entries and all(e["phase"] == "queue.job.bookkeeping_failed" for e in entries)
    assert "database is locked" in entries[0]["error"]
