"""Hot-path ASGI dispatch benchmarks for Karu Phase 1."""

from __future__ import annotations

import statistics
import time

import pytest

from karu import App, Options, Routes
from karu.config import read_testing_env
from karu.routing import Router
from karu.testing import call_asgi
from karu.web import Request, Response, json


@pytest.mark.benchmark
async def test_benchmark_plain_json_dispatch() -> None:
    def api(router: Router) -> None:
        async def ping(r: Request) -> Response:
            del r
            return json({"status": "ok"})

        router.get("/ping", ping)

    app = App(Options(env=read_testing_env(), routes=Routes(api=api)))
    async with app:
        for _ in range(50):
            warmup = await call_asgi(app, "GET", "/api/ping")
            assert warmup.status == 200

        samples_us: list[float] = []
        for _ in range(500):
            t0 = time.perf_counter_ns()
            res = await call_asgi(app, "GET", "/api/ping")
            t1 = time.perf_counter_ns()
            assert res.status == 200
            samples_us.append((t1 - t0) / 1000.0)

    p50_us = statistics.median(samples_us)
    p95_us = sorted(samples_us)[int(len(samples_us) * 0.95) - 1]
    print(f"\n[benchmark] plain JSON call_asgi (n=500): p50={p50_us:.1f} us, p95={p95_us:.1f} us")
    assert p50_us < 2000.0
