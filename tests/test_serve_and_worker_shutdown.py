"""Unit tests for ServeCommand shutdown/workers wiring and Worker bounded graceful shutdown."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any

import pytest
import uvicorn

from karu import App, Options
from karu.config import Env
from karu.console import Console, ServeCommand
from karu.queue import QueueManager, Worker, job
from karu.queue.commands import QueueWorkCommand
from karu.queue.drivers_local import MemoryDriver
from karu.testing import CommandTester


async def test_serve_command_wires_shutdown_timeout_and_warns_on_multi_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    class _FakeServer:
        def __init__(self, cfg: uvicorn.Config) -> None:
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
            "SERVER_SHUTDOWN_TIMEOUT": "12",
            "SERVER_WORKERS": "4",
            "BROADCAST_DRIVER": "null",
        }
    )
    app = App(Options(env=env, commands=(ServeCommand(),)))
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
        def __init__(self, cfg: uvicorn.Config) -> None:
            captured["timeout_graceful_shutdown"] = cfg.timeout_graceful_shutdown

        async def serve(self) -> None:
            captured["served"] = True

    monkeypatch.setattr("karu.console.builtin.GracefulServer", _FakeServer)

    env = Env({"APP_ENV": "local", "SERVER_SHUTDOWN_TIMEOUT": "7", "SERVER_WORKERS": "1"})
    app = App(Options(env=env, commands=(ServeCommand(),)))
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

    env = Env({"APP_ENV": "local", "SERVER_SHUTDOWN_TIMEOUT": "19"})
    app = App(Options(env=env))
    runner = Console(app=app, commands=(QueueWorkCommand(),))

    assert await runner.arun(("queue:work", "--stop-when-empty")) == 0
    assert await runner.arun(("queue:work", "--stop-when-empty", "--shutdown-timeout=4.5")) == 0
    assert seen_timeouts == [19.0, 4.5]
