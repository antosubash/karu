"""Hot-path ASGI dispatch benchmarks for Karu Phase 1."""

from __future__ import annotations

import runpy
import statistics
import time
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from pydantic import MISSING, BaseModel
from sqlalchemy import select
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu import App, Options, Routes, orm
from karu._internal.json import SecretStr
from karu.cache import CacheManager, MemoryStore
from karu.config import read_testing_env
from karu.config.models import DatabaseConfig
from karu.db import open_db
from karu.routing import Router
from karu.schema import Schema
from karu.testing import call_asgi
from karu.validation import validate_request
from karu.web import Request, Response, json_response


@pytest.mark.benchmark
async def test_benchmark_plain_json_dispatch() -> None:
    def api(router: Router) -> None:
        async def ping(request: Request) -> Response:
            del request
            return json_response({"status": "ok"})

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


class _Base(orm.Model, DeclarativeBase):
    pass


class _BenchModel(_Base):
    __tablename__ = "bench_models"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]
    score: Mapped[int]


async def _all_rows(db: Any) -> list[_BenchModel]:
    async with db.session(read_only=True) as s:
        return list(await s.scalars(sa.select(_BenchModel)))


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
            items = await _all_rows(db)
            assert len(items) == 100

        samples_us: list[float] = []
        for _ in range(200):
            t0 = time.perf_counter_ns()
            items = await _all_rows(db)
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


class _BenchBase(DeclarativeBase):
    pass


class _BenchRow(_BenchBase):
    __tablename__ = "bench_rows"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]


@pytest.mark.benchmark
@pytest.mark.parametrize("rows", [1, 100])
async def test_benchmark_session_read(rows: int) -> None:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        await Schema(db).create("bench_rows", lambda t: (t.id(), t.string("name", 80)))
        await db.table("bench_rows").insert_many([{"name": f"item-{i}"} for i in range(rows)])
        samples_us: list[float] = []
        for n in range(320):
            t0 = time.perf_counter_ns()
            async with db.session() as session:
                found = (await session.scalars(select(_BenchRow))).all()
            t1 = time.perf_counter_ns()
            assert len(found) == rows
            if n >= 20:
                samples_us.append((t1 - t0) / 1000.0)

        p50_us = statistics.median(samples_us)
        p95_us = sorted(samples_us)[int(len(samples_us) * 0.95) - 1]
        print(
            f"\n[benchmark] db.session() {rows} rows SQLite (n=300): "
            f"p50={p50_us:.1f} us, p95={p95_us:.1f} us"
        )
        assert p50_us < 10000.0
    finally:
        await db.close()


class _BenchPatchPayload(BaseModel):
    title: str
    score: int
    note: str | MISSING = MISSING


@pytest.mark.benchmark
async def test_benchmark_json_validation() -> None:
    def api(router: Router) -> None:
        async def patch_item(request: Request) -> Response:
            payload = await validate_request(request, _BenchPatchPayload)
            return json_response(
                {
                    "title": payload.title,
                    "score": payload.score,
                    "has_note": payload.note is not MISSING,
                }
            )

        router.post("/items", patch_item)

    raw_body = b'{"title":"alpha","score":42}'
    headers = {"content-type": "application/json"}
    app = App(Options(env=read_testing_env(), routes=Routes(api=api)))
    async with app:
        for _ in range(50):
            warmup = await call_asgi(
                app, "POST", "/api/items", body_chunks=(raw_body,), headers=headers
            )
            assert warmup.status == 200

        samples_us: list[float] = []
        for _ in range(500):
            t0 = time.perf_counter_ns()
            res = await call_asgi(
                app, "POST", "/api/items", body_chunks=(raw_body,), headers=headers
            )
            t1 = time.perf_counter_ns()
            assert res.status == 200
            samples_us.append((t1 - t0) / 1000.0)

    p50_us = statistics.median(samples_us)
    p95_us = sorted(samples_us)[int(len(samples_us) * 0.95) - 1]
    print(
        "\n[benchmark] Pydantic v2 + MISSING raw JSON (n=500): "
        f"p50={p50_us:.1f} us, p95={p95_us:.1f} us"
    )
    assert p50_us < 3000.0


@pytest.mark.benchmark
async def test_benchmark_cache_memo() -> None:
    manager = CacheManager({"default": MemoryStore()})
    memo = manager.memo()
    await memo.put("hot", {"value": 123, "items": [1, 2, 3]}, ttl=60.0)
    try:
        for _ in range(50):
            hit = await memo.get("hot")
            assert hit is not None and hit["value"] == 123

        samples_us: list[float] = []
        for _ in range(1000):
            t0 = time.perf_counter_ns()
            hit = await memo.get("hot")
            t1 = time.perf_counter_ns()
            assert hit is not None and hit["value"] == 123
            samples_us.append((t1 - t0) / 1000.0)

        p50_us = statistics.median(samples_us)
        p95_us = sorted(samples_us)[int(len(samples_us) * 0.95) - 1]
        print(f"\n[benchmark] Cache memo hit (n=1000): p50={p50_us:.1f} us, p95={p95_us:.1f} us")
        assert p50_us < 500.0
    finally:
        await manager.close()


@pytest.mark.benchmark
async def test_benchmark_queue_dispatch_and_pop() -> None:
    from karu.queue import DatabaseDriver, JobEnvelope, create_queue_tables

    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        await create_queue_tables(Schema(db))
        driver = DatabaseDriver(db)
        base_env = JobEnvelope(
            id="bench-job",
            job_name="bench.noop",
            payload={"n": 1},
            queue="default",
        )

        for _ in range(20):
            await driver.push(base_env)
            popped = await driver.pop(("default",))
            assert popped is not None
            await driver.ack(popped[0])

        samples_us: list[float] = []
        for _ in range(200):
            t0 = time.perf_counter_ns()
            await driver.push(base_env)
            popped = await driver.pop(("default",))
            assert popped is not None
            await driver.ack(popped[0])
            t1 = time.perf_counter_ns()
            samples_us.append((t1 - t0) / 1000.0)

        p50_us = statistics.median(samples_us)
        p95_us = sorted(samples_us)[int(len(samples_us) * 0.95) - 1]
        print(
            "\n[benchmark] Queue push+pop+ack SQLite (n=200): "
            f"p50={p50_us:.1f} us, p95={p95_us:.1f} us"
        )
        assert p50_us < 10000.0
    finally:
        await db.close()


_REQUEST_BENCHMARK = Path(__file__).parents[2] / "benchmarks" / "request_cpu.py"


async def test_the_request_benchmark_runs(tmp_path: Path) -> None:
    benchmark = runpy.run_path(str(_REQUEST_BENCHMARK))
    results = await benchmark["measure"](
        f"sqlite:///{tmp_path / 'x.db'}", rounds=1, round_seconds=0.001
    )
    assert results.keys() == benchmark["CASES"].keys()
    assert all(value > 0 for value in results.values())
    table = benchmark["report"](results, results)
    assert table.count("+0.0%") == len(results)


async def test_the_request_benchmark_survives_a_coarse_clock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = time.process_time
    monkeypatch.setattr(time, "process_time", lambda: clock() // 0.0156 * 0.0156)
    benchmark = runpy.run_path(str(_REQUEST_BENCHMARK))
    results = await benchmark["measure"](
        f"sqlite:///{tmp_path / 'x.db'}", rounds=1, round_seconds=0.04
    )
    assert all(value > 0 for value in results.values())


async def test_the_admin_benchmark_runs(tmp_path: Path) -> None:
    path = Path(__file__).parents[2] / "benchmarks" / "admin_cpu.py"
    benchmark = runpy.run_path(str(path))
    results = await benchmark["measure"](
        f"sqlite:///{tmp_path / 'admin.db'}", rows=20, categories=5, iterations=2
    )
    assert len(results) == 5
    assert all(value > 0 for value in results.values())
    assert benchmark["report"](results, results).count("+0.0%") == len(results)


async def test_the_teams_benchmark_runs(tmp_path: Path) -> None:
    path = Path(__file__).parents[2] / "benchmarks" / "teams_cpu.py"
    benchmark = runpy.run_path(str(path))
    results = await benchmark["measure"](
        f"sqlite:///{tmp_path / 'teams.db'}", teams=5, members_in_team=5, iterations=2
    )
    assert len(results) == 7
    assert all(value > 0 for value in results.values())
    assert benchmark["report"](results, results).count("+0.0%") == len(results)


async def test_the_scaling_benchmark_runs(tmp_path: Path) -> None:
    path = Path(__file__).parents[2] / "benchmarks" / "scaling_cpu.py"
    benchmark = runpy.run_path(str(path))
    results = await benchmark["measure"](
        f"sqlite:///{tmp_path / 'scaling.db'}", route_count=40, row_count=100, iterations=2
    )
    assert len(results) == 8
    assert all(value > 0 for value in results.values())
    assert benchmark["report"](results, results).count("+0.0%") == len(results)


def test_karu_top_level_imports_stay_lazy() -> None:
    import subprocess
    import sys

    script = (
        "import sys, karu; "
        "assert 'karu.testing' not in sys.modules; "
        "assert 'karu.openapi' not in sys.modules; "
        "from karu import App, Options; "
        "assert 'karu.testing' not in sys.modules; "
        "assert 'karu.openapi' not in sys.modules"
    )
    subprocess.check_call([sys.executable, "-c", script])  # noqa: S603
