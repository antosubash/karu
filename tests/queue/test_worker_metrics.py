"""Queue results in ``/metrics``: a worker's own endpoint and the failed jobs in the store."""

from __future__ import annotations

import asyncio
import re
import socket
from types import SimpleNamespace
from typing import Any

import httpx2
import pytest
from console_helpers import console_ctx

from karu import App, MetricsConfig, Options
from karu.config.env import read_testing_env
from karu.metrics.collectors import (
    BuiltinMetrics,
    _sample_engine_pool,
    record_queue_job,
    setup_app_metrics,
)
from karu.queue import Worker, job
from karu.queue.commands import QueueWorkCommand
from karu.testing import TestClient


@job(tries=1)
class _Breaks:
    async def handle(self) -> None:
        raise RuntimeError("boom")


@job
class _Works:
    async def handle(self) -> None:
        return None


def _app(metrics: MetricsConfig | None = None, **env: str) -> App:
    return App(
        Options(
            env=read_testing_env({"QUEUE_DRIVER": "memory", **env}),
            jobs=(_Breaks, _Works),
            metrics=metrics,
        )
    )


async def _until_listening(out: Any) -> str:
    async with asyncio.timeout(5):
        while (found := re.search(r"http://\S+", out.getvalue())) is None:
            await asyncio.sleep(0.01)
    return found.group()


async def test_a_worker_serves_the_results_of_its_jobs() -> None:
    app = _app(MetricsConfig(auth_token="scrape"))
    async with app, app.scope():
        await app.queue.dispatch(_Works())
        await app.queue.dispatch(_Breaks())
        ctx, out = console_ctx(app, ("--metrics-port", "0"), command=QueueWorkCommand())
        working = asyncio.create_task(QueueWorkCommand().handle(ctx))
        url = await _until_listening(out)
        assert url.startswith("http://127.0.0.1:")
        assert url.endswith("/metrics")
        async with httpx2.AsyncClient(headers={"Authorization": "Bearer scrape"}) as http:
            # A scrape reads the stored failures and the counters at two moments: wait for one
            # that has both.
            counted, stored = 'status="failed"', 'karu_queue_failed_jobs{connection="memory"} 1'
            async with asyncio.timeout(5):
                body = ""
                while counted not in body or stored not in body:
                    await asyncio.sleep(0.01)
                    body = (await http.get(url)).text
            assert 'karu_queue_jobs_total{queue="default",status="processed"} 1' in body
            assert 'karu_queue_jobs_total{queue="default",status="failed"} 1' in body
            assert 'karu_queue_failed_jobs{connection="memory"} 1' in body
            assert (await http.get(url, headers={"Authorization": "Bearer no"})).status_code == 401
            assert (await http.get(url.removesuffix("metrics"))).status_code == 404
            assert (await http.post(url)).status_code == 405
        app.stop_event.set()
        assert await asyncio.wait_for(working, 5) == 0
        with pytest.raises(httpx2.ConnectError):
            async with httpx2.AsyncClient() as http:
                await http.get(url)


async def test_a_worker_says_when_metrics_are_off() -> None:
    app = _app()
    async with app, app.scope():
        ctx, out = console_ctx(app, ("--metrics-port", "0"), command=QueueWorkCommand())
        assert await QueueWorkCommand().handle(ctx) == 1
        assert "METRICS_ENABLED=true" in out.getvalue()


async def test_a_worker_says_when_the_metrics_port_is_taken() -> None:
    app = _app(MetricsConfig())
    with socket.create_server(("127.0.0.1", 0)) as taken:
        port = str(taken.getsockname()[1])
        async with app, app.scope():
            ctx, out = console_ctx(app, ("--metrics-port", port), command=QueueWorkCommand())
            assert await QueueWorkCommand().handle(ctx) == 1
            assert f"127.0.0.1:{port}" in out.getvalue()


async def test_the_web_process_reports_failed_jobs_of_other_processes() -> None:
    app = _app(MetricsConfig())
    async with TestClient(app) as client:
        # Even before this process has used the queue itself.
        assert (
            'karu_queue_failed_jobs{connection="memory"} 0' in (await client.get("/metrics")).text
        )
        await app.queue.dispatch(_Breaks())
        await Worker(app.queue, stop_when_empty=True).run()
        assert (
            'karu_queue_failed_jobs{connection="memory"} 1' in (await client.get("/metrics")).text
        )
        await app.queue.forget_failed((await app.queue.failed_jobs())[0].uuid)
        assert (
            'karu_queue_failed_jobs{connection="memory"} 0' in (await client.get("/metrics")).text
        )


async def test_failed_jobs_of_a_shared_connection_are_reported_too() -> None:
    class _Shared:
        is_shared = True

        async def push(self, envelope: Any) -> None: ...

        async def failed_count(self) -> int:
            return 4

    app = App(
        Options(
            env=read_testing_env({"QUEUE_DRIVER": "sync"}),
            metrics=MetricsConfig(),
            queue_connections={"audit": _Shared()},
        )
    )
    async with TestClient(app) as client:
        body = (await client.get("/metrics")).text
    assert 'karu_queue_failed_jobs{connection="audit"} 4' in body
    assert 'karu_queue_failed_jobs{connection="sync"}' not in body
    assert 'karu_queue_failed_jobs{connection="memory"}' not in body


async def test_an_unreachable_store_reports_nothing_instead_of_the_last_numbers() -> None:
    class _Shared:
        is_shared = True
        broken: str = ""

        async def push(self, envelope: Any) -> None: ...

        async def _count(self) -> int:
            if self.broken == "hangs":
                await asyncio.sleep(60)
            if self.broken:
                raise ConnectionError("down")
            return 3

        async def failed_count(self) -> int:
            return await self._count()

        async def pending_count(self, queue: str) -> int:
            return await self._count()

    driver = _Shared()
    app = App(
        Options(
            env=read_testing_env({"QUEUE_DRIVER": "audit"}),
            metrics=MetricsConfig(),
            queue_connections={"audit": driver},
        )
    )
    async with app:
        assert app.metrics is not None
        body = await app.metrics.render_async()
        assert 'karu_queue_failed_jobs{connection="audit"} 3' in body
        assert 'karu_queue_depth{queue="default"} 3' in body
        for driver.broken in ("raises", "hangs"):
            with pytest.MonkeyPatch.context() as patch:
                patch.setattr("karu.metrics.collectors._STORE_TIMEOUT", 0.01)
                body = await app.metrics.render_async()
            assert "karu_queue_failed_jobs{" not in body
            assert "karu_queue_depth{" not in body


async def test_a_hanging_store_holds_a_scrape_up_only_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Hangs:
        async def push(self, envelope: Any) -> None: ...

        async def pending_count(self, queue: str) -> int:
            await asyncio.sleep(60)
            return 0

    monkeypatch.setattr("karu.metrics.collectors._STORE_TIMEOUT", 0.2)
    app = App(
        Options(
            env=read_testing_env({"QUEUE_DRIVER": "slow"}),
            metrics=MetricsConfig(),
            queue_connections={"slow": _Hangs()},
        )
    )
    async with app:
        assert app.metrics is not None
        for number in range(20):
            record_queue_job(app, f"q{number}", "dispatched")
        async with asyncio.timeout(2):
            assert "karu_queue_depth{" not in await app.metrics.render_async()


async def test_a_hanging_store_does_not_hide_the_failed_jobs_of_another(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Shared:
        is_shared = True

        def __init__(self, seconds: float) -> None:
            self.seconds = seconds

        async def push(self, envelope: Any) -> None: ...

        async def failed_count(self) -> int:
            await asyncio.sleep(self.seconds)
            return 3

    monkeypatch.setattr("karu.metrics.collectors._STORE_TIMEOUT", 0.2)
    app = App(
        Options(
            env=read_testing_env({"QUEUE_DRIVER": "sync"}),
            metrics=MetricsConfig(),
            queue_connections={"a_down": _Shared(60), "b_up": _Shared(0.01), "c_down": _Shared(60)},
        )
    )
    async with app:
        assert app.metrics is not None
        body = await app.metrics.render_async()
    assert 'karu_queue_failed_jobs{connection="b_up"} 3' in body
    assert "_down" not in body


async def test_a_server_that_does_not_start_is_explained(monkeypatch: pytest.MonkeyPatch) -> None:
    def times_out(*_args: object, **_kwargs: object) -> None:
        raise TimeoutError

    monkeypatch.setattr("karu.metrics._server.serve_metrics", times_out)
    app = _app(MetricsConfig())
    async with app, app.scope():
        ctx, out = console_ctx(app, ("--metrics-port", "0"), command=QueueWorkCommand())
        assert await QueueWorkCommand().handle(ctx) == 1
        assert "didn't start in time" in out.getvalue()


def test_an_idle_pool_has_no_overflow() -> None:
    _, builtin = setup_app_metrics(SimpleNamespace(), MetricsConfig())
    assert isinstance(builtin, BuiltinMetrics)
    assert builtin.db_pool_overflow is not None
    # SQLAlchemy counts from minus the pool's size.
    pool = SimpleNamespace(overflow=lambda: -4)
    _sample_engine_pool(SimpleNamespace(pool=pool), "primary", builtin)
    assert builtin.db_pool_overflow.value(connection="primary") == 0
