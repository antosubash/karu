"""Hot-path ASGI dispatch benchmarks for Karu Phase 1."""

from __future__ import annotations

import statistics
import time
from typing import Annotated

import pytest

from karu import App, Options, Routes, model
from karu._internal.json import SecretStr
from karu.config import read_testing_env
from karu.config.models import DatabaseConfig
from karu.db import open_db
from karu.routing import Router
from karu.schema import Schema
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


@pytest.mark.benchmark
async def test_benchmark_db_select_by_pk() -> None:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        await Schema(db).create("bench_items", lambda t: (t.id(), t.string("name", 80)))
        inserted = await db.table("bench_items").insert({"name": "alpha"}, returning=("id",))
        pk = inserted.rows[0]["id"]

        for _ in range(50):
            row = await db.table("bench_items").where("id", pk).first()
            assert row is not None and row["name"] == "alpha"

        samples_us: list[float] = []
        for _ in range(500):
            t0 = time.perf_counter_ns()
            row = await db.table("bench_items").where("id", pk).first()
            t1 = time.perf_counter_ns()
            assert row is not None and row["name"] == "alpha"
            samples_us.append((t1 - t0) / 1000.0)

        p50_us = statistics.median(samples_us)
        p95_us = sorted(samples_us)[int(len(samples_us) * 0.95) - 1]
        print(
            "\n[benchmark] DB select by PK SQLite (n=500): "
            f"p50={p50_us:.1f} us, p95={p95_us:.1f} us"
        )
        assert p50_us < 5000.0
    finally:
        await db.close()


@model.dataclass(kw_only=True, slots=True, table="bench_models")
class _BenchModel(model.Model):
    id: Annotated[int | None, model.pk()] = None
    name: str
    score: int


@pytest.mark.benchmark
async def test_benchmark_model_hydration() -> None:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        await Schema(db).create(
            "bench_models",
            lambda t: (t.id(), t.string("name", 80), t.integer("score")),
        )
        await db.table("bench_models").insert_many(
            [{"name": f"item-{i}", "score": i} for i in range(100)]
        )

        for _ in range(20):
            items = await model.query(_BenchModel, db=db).get()
            assert len(items) == 100

        samples_us: list[float] = []
        for _ in range(200):
            t0 = time.perf_counter_ns()
            items = await model.query(_BenchModel, db=db).get()
            t1 = time.perf_counter_ns()
            assert len(items) == 100
            samples_us.append((t1 - t0) / 1000.0)

        p50_us = statistics.median(samples_us)
        p95_us = sorted(samples_us)[int(len(samples_us) * 0.95) - 1]
        print(
            "\n[benchmark] ModelQuery.get() 100 rows SQLite (n=200): "
            f"p50={p50_us:.1f} us, p95={p95_us:.1f} us"
        )
        assert p50_us < 10000.0
    finally:
        await db.close()
