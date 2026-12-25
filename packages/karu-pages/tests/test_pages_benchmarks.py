"""Performance and benchmark smoke tests for karu-pages."""

from __future__ import annotations

import runpy
import statistics
import time
from pathlib import Path

import pytest
from karu import App, Options, db, services_of
from karu.auth import ModelUsers
from karu.config import read_testing_env
from karu.migrate import Migrator
from karu.testing import call_asgi
from pages_app import User

from karu_pages import Page, PagesPackage, anyone, render_blocks, validate_blocks
from karu_pages.migrations import MIGRATIONS
from karu_pages.presets import builtin_presets
from karu_pages.settings import Settings

_PAGES_BENCHMARK = Path(__file__).parents[3] / "benchmarks" / "pages_cpu.py"


async def test_the_pages_benchmark_script_runs(tmp_path: Path) -> None:
    """Verify benchmarks/pages_cpu.py runs cleanly and produces positive measurements."""
    benchmark = runpy.run_path(str(_PAGES_BENCHMARK))
    results = await benchmark["measure"](
        f"sqlite:///{tmp_path / 'bench.db'}", rounds=1, round_seconds=0.005
    )
    assert len(results) >= 10
    assert all(value > 0 for value in results.values())
    table = benchmark["report"](results, results)
    assert table.count("+0.0%") == len(results)


@pytest.mark.benchmark
async def test_benchmark_public_page_render_and_block_validation(tmp_path: Path) -> None:
    """Ensure public SSR page rendering and block validation stay well within latency budgets."""
    env = read_testing_env(
        {
            "APP_ENV": "production",
            "APP_URL": "http://localhost",
            "DB_URL": f"sqlite:///{tmp_path / 'perf.db'}",
            "LOG_LEVEL": "error",
        }
    )
    app = App(Options(env=env, packages=(PagesPackage(can_edit=anyone),), users=ModelUsers(User)))
    async with app:
        async with app.scope():
            await Migrator(app.db, MIGRATIONS).run()
            registry = services_of(Settings).registry
            preset = next(p for p in builtin_presets() if p.name == "landing")
            blocks = validate_blocks(preset.blocks(), registry)
            async with db.session() as session:
                session.add(
                    Page(
                        title="Perf Landing",
                        slug="perf-landing",
                        description="Benchmark page",
                        status="published",
                        blocks=blocks,
                    )
                )

        # Warmup
        for _ in range(10):
            res = await call_asgi(app, "GET", "/pages/perf-landing")
            assert res.status == 200

        render_samples_us: list[float] = []
        async with app.scope():
            for _ in range(100):
                t0 = time.perf_counter_ns()
                html = await render_blocks(blocks, editing=False, registry=registry)
                t1 = time.perf_counter_ns()
                assert html
                render_samples_us.append((t1 - t0) / 1000.0)

        http_samples_us: list[float] = []
        for _ in range(100):
            t0 = time.perf_counter_ns()
            res = await call_asgi(app, "GET", "/pages/perf-landing")
            t1 = time.perf_counter_ns()
            assert res.status == 200
            http_samples_us.append((t1 - t0) / 1000.0)

    render_p50 = statistics.median(render_samples_us)
    http_p50 = statistics.median(http_samples_us)
    assert render_p50 < 15_000.0, f"render_blocks p50 regressed to {render_p50:.1f} us"
    assert http_p50 < 50_000.0, f"GET /pages/perf-landing p50 regressed to {http_p50:.1f} us"
