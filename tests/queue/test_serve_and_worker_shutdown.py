"""Unit tests for ServeCommand shutdown/workers wiring and Worker bounded graceful shutdown."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, replace
from typing import Any

import pytest
import uvicorn

from karu import App, Options
from karu.config import Env
from karu.console import Console, ServeCommand
from karu.console._serve import build_uvicorn_config
from karu.queue import QueueManager, Worker, job
from karu.queue.commands import QueueWorkCommand
from karu.queue.drivers_local import MemoryDriver
from karu.queue.worker import _raise_first_error
from karu.testing import CommandTester


async def test_serve_command_wires_shutdown_timeout_and_warns_on_multi_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    class _FakeServer:
        def __init__(self, cfg: uvicorn.Config, *, on_exit: Any = None, **_: Any) -> None:
            captured["proxy_headers"] = cfg.proxy_headers
            captured["timeout_graceful_shutdown"] = cfg.timeout_graceful_shutdown
            captured["host"] = cfg.host
            captured["port"] = cfg.port

        async def serve(self) -> None:
            captured["served"] = True

    monkeypatch.setattr("karu.console.builtin.GracefulServer", _FakeServer)

    env = Env(
        {
            "APP_ENV": "local",
            "SERVER_WORKERS": "4",
            "BROADCAST_DRIVER": "null",
        }
    )
    app = App(
        Options(
            env=env,
            configure=lambda cfg, _: replace(
                cfg, server=replace(cfg.server, shutdown_timeout=12.0)
            ),
            commands=(ServeCommand(),),
        )
    )
    res = await CommandTester(app).run("serve", "--host", "127.0.0.1", "--port", "9124")
    assert res.exit_code == 0
    assert captured == {
        "proxy_headers": False,
        "timeout_graceful_shutdown": 12,
        "host": "127.0.0.1",
        "port": 9124,
        "served": True,
    }
    assert "SERVER_WORKERS=4" in res.output
    assert "uvicorn" in res.output


async def test_serve_command_does_not_warn_for_single_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    class _FakeServer:
        def __init__(self, cfg: uvicorn.Config, *, on_exit: Any = None, **_: Any) -> None:
            captured["timeout_graceful_shutdown"] = cfg.timeout_graceful_shutdown

        async def serve(self) -> None:
            captured["served"] = True

    monkeypatch.setattr("karu.console.builtin.GracefulServer", _FakeServer)

    env = Env({"APP_ENV": "local", "SERVER_WORKERS": "1"})
    app = App(
        Options(
            env=env,
            configure=lambda cfg, _: replace(cfg, server=replace(cfg.server, shutdown_timeout=7.0)),
            commands=(ServeCommand(),),
        )
    )
    res = await CommandTester(app).run("serve")
    assert res.exit_code == 0
    assert captured == {"timeout_graceful_shutdown": 7, "served": True}
    assert "SERVER_WORKERS" not in res.output


async def test_worker_cancels_hung_job_when_shutdown_timeout_expires() -> None:
    started = asyncio.Event()
    cancelled = asyncio.Event()

    @job(name="test.hung_job")
    @dataclass
    class HungJob:
        async def handle(self) -> None:
            started.set()
            try:
                await asyncio.sleep(60.0)
            except asyncio.CancelledError:
                cancelled.set()
                raise

    manager = QueueManager(drivers={"default": MemoryDriver()}, default="default")
    manager.register_job(HungJob)
    await manager.dispatch(HungJob())

    stop_event = asyncio.Event()
    worker = Worker(
        manager,
        stop_event=stop_event,
        shutdown_timeout=0.06,
        min_sleep=0.01,
    )
    run_task = asyncio.create_task(worker.run())
    await asyncio.wait_for(started.wait(), timeout=2.0)

    t0 = time.monotonic()
    worker.stop()
    processed = await asyncio.wait_for(run_task, timeout=2.0)
    elapsed = time.monotonic() - t0

    assert processed == 0
    assert cancelled.is_set()
    assert elapsed < 1.0


async def test_worker_lets_fast_job_finish_within_shutdown_timeout() -> None:
    started = asyncio.Event()
    finished = asyncio.Event()

    @job(name="test.fast_job")
    @dataclass
    class FastJob:
        async def handle(self) -> None:
            started.set()
            await asyncio.sleep(0.05)
            finished.set()

    manager = QueueManager(drivers={"default": MemoryDriver()}, default="default")
    manager.register_job(FastJob)
    await manager.dispatch(FastJob())

    stop_event = asyncio.Event()
    worker = Worker(
        manager,
        stop_event=stop_event,
        shutdown_timeout=1.0,
        min_sleep=0.01,
    )
    run_task = asyncio.create_task(worker.run())
    await asyncio.wait_for(started.wait(), timeout=2.0)

    worker.stop()
    processed = await asyncio.wait_for(run_task, timeout=2.0)

    assert processed == 1
    assert finished.is_set()


async def test_queue_work_command_wires_shutdown_timeout_from_config_and_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen_timeouts: list[float | None] = []
    real_worker_cls = Worker

    class _SpyWorker(real_worker_cls):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            seen_timeouts.append(kwargs.get("shutdown_timeout"))
            super().__init__(*args, **kwargs)

    monkeypatch.setattr("karu.queue.commands.Worker", _SpyWorker)

    env = Env({"APP_ENV": "local"})
    app = App(
        Options(
            env=env,
            configure=lambda cfg, _: replace(
                cfg, server=replace(cfg.server, shutdown_timeout=19.0)
            ),
        )
    )
    runner = Console(app=app, commands=(QueueWorkCommand(),))

    assert await runner.arun(("queue:work", "--stop-when-empty")) == 0
    assert await runner.arun(("queue:work", "--stop-when-empty", "--shutdown-timeout=4.5")) == 0
    assert await runner.arun(("queue:work", "--stop-when-empty", "--shutdown-timeout=500ms")) == 0
    assert seen_timeouts == [19.0, 4.5, 0.5]


def test_uvicorn_does_not_log_request_urls() -> None:
    config = build_uvicorn_config(object(), host="127.0.0.1", port=8000, shutdown_timeout=1)
    assert config.access_log is False


def test_build_uvicorn_config_rounds_subsecond_and_validates_shutdown_timeout() -> None:
    dummy_app = object()
    assert (
        build_uvicorn_config(
            dummy_app, host="127.0.0.1", port=8000, shutdown_timeout=0.5
        ).timeout_graceful_shutdown
        == 1
    )
    assert (
        build_uvicorn_config(
            dummy_app, host="127.0.0.1", port=8000, shutdown_timeout=0.0
        ).timeout_graceful_shutdown
        == 0
    )
    assert (
        build_uvicorn_config(
            dummy_app, host="127.0.0.1", port=8000, shutdown_timeout=-1.0
        ).timeout_graceful_shutdown
        == 0
    )
    for bad in (float("inf"), float("-inf"), float("nan")):
        with pytest.raises(ValueError, match="finite"):
            build_uvicorn_config(dummy_app, host="127.0.0.1", port=8000, shutdown_timeout=bad)


async def test_worker_max_jobs_drains_in_flight_without_applying_shutdown_timeout() -> None:
    completed: list[str] = []

    @job(name="test.timed_job")
    @dataclass
    class TimedJob:
        label: str
        delay: float

        async def handle(self) -> None:
            await asyncio.sleep(self.delay)
            completed.append(self.label)

    manager = QueueManager(drivers={"default": MemoryDriver()}, default="default")
    manager.register_job(TimedJob)
    await manager.dispatch(TimedJob(label="fast", delay=0.01))
    await manager.dispatch(TimedJob(label="slow", delay=0.15))

    worker = Worker(
        manager,
        concurrency=2,
        max_jobs=2,
        shutdown_timeout=0.04,
        min_sleep=0.01,
    )
    processed = await asyncio.wait_for(worker.run(), timeout=2.0)
    assert processed == 2
    assert set(completed) == {"fast", "slow"}


async def test_worker_outer_cancel_during_bounded_drain_cancels_in_flight_job() -> None:
    started = asyncio.Event()
    cancelled = asyncio.Event()

    @job(name="test.outer_cancel_job")
    @dataclass
    class OuterCancelJob:
        async def handle(self) -> None:
            started.set()
            try:
                await asyncio.sleep(60.0)
            except asyncio.CancelledError:
                cancelled.set()
                raise

    manager = QueueManager(drivers={"default": MemoryDriver()}, default="default")
    manager.register_job(OuterCancelJob)
    await manager.dispatch(OuterCancelJob())

    worker = Worker(manager, shutdown_timeout=5.0, min_sleep=0.01)
    run_task = asyncio.create_task(worker.run())
    await asyncio.wait_for(started.wait(), timeout=2.0)

    worker.stop()
    await asyncio.sleep(0.02)
    run_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(run_task, timeout=2.0)

    assert cancelled.is_set()


async def test_drain_in_flight_retrieves_all_exceptions_before_raising() -> None:
    unhandled: list[dict[str, Any]] = []
    loop = asyncio.get_running_loop()
    prev_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, ctx: unhandled.append(ctx))
    try:

        async def _boom(msg: str) -> None:
            raise RuntimeError(msg)

        t1 = asyncio.create_task(_boom("first"))
        t2 = asyncio.create_task(_boom("second"))
        await asyncio.wait({t1, t2})

        with pytest.raises(RuntimeError, match=r"first|second"):
            _raise_first_error({t1, t2})
        del t1, t2
        import gc

        gc.collect()
    finally:
        loop.set_exception_handler(prev_handler)

    assert unhandled == []


async def test_queue_work_command_rejects_invalid_shutdown_timeout_and_allows_zero() -> None:
    app = App(Options(env=Env({"APP_ENV": "local"})))
    app_console = Console(app=app, commands=(QueueWorkCommand(),))

    for bad in ("-5", "nan", "inf", "abc"):
        assert (
            await app_console.arun(("queue:work", "--stop-when-empty", f"--shutdown-timeout={bad}"))
            == 2
        )
    assert await app_console.arun(("queue:work", "--stop-when-empty", "--shutdown-timeout=0")) == 0

    manager = QueueManager(drivers={"default": MemoryDriver()}, default="default")
    for bad_val in (-1.0, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="shutdown_timeout"):
            Worker(manager, shutdown_timeout=bad_val)
