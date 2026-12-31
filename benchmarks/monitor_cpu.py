"""Measure latency, CPU profile, and concurrency stress of karu-monitor without a network.

uv run python benchmarks/monitor_cpu.py
uv run python benchmarks/monitor_cpu.py --profile
uv run python benchmarks/monitor_cpu.py --stress
uv run python benchmarks/monitor_cpu.py --save before.json
uv run python benchmarks/monitor_cpu.py --compare before.json
"""

from __future__ import annotations

import argparse
import asyncio
import cProfile
import io
import json
import pstats
import statistics
import tempfile
import time
import tracemalloc
from pathlib import Path
from typing import Any

from karu import Options, Routes, db
from karu.crypt import generate_key
from karu.migrate import Migrator
from karu.routing import Router
from karu.testing import TestClient
from karu.web import Request, Response, json_response
from karu_monitor import (
    MONITOR_AGGREGATES_ENABLED,
    MONITOR_RECORDING,
    MONITOR_SAMPLE_RATE,
    MonitorPackage,
    prune_aggregates_before,
    prune_before,
)


def _routes(router: Router) -> None:
    async def work(request: Request) -> Response:
        await db.select("SELECT 1 AS a")
        await db.select("SELECT :n AS b", {"n": 42})
        return json_response({"ok": True})

    async def heavy(request: Request) -> Response:
        for i in range(6):
            await db.select("SELECT :v AS v", {"v": i})
        return json_response({"ok": True})

    async def boom(request: Request) -> Response:
        raise RuntimeError("stress test boom")

    router.get("/work", work).name("work")
    router.get("/heavy", heavy).name("heavy")
    router.get("/boom", boom).name("boom")


async def _measure_get(
    client: TestClient, path: str, *, warmup: int, iterations: int
) -> dict[str, float]:
    for _ in range(warmup):
        (await client.get(path)).assert_ok()

    samples_ms: list[float] = []
    for _ in range(iterations):
        t0 = time.perf_counter()
        (await client.get(path)).assert_ok()
        samples_ms.append((time.perf_counter() - t0) * 1000.0)

    samples_ms.sort()
    p50 = statistics.median(samples_ms)
    p95 = samples_ms[int(len(samples_ms) * 0.95)]
    p99 = samples_ms[min(len(samples_ms) - 1, int(len(samples_ms) * 0.99))]
    mean = statistics.fmean(samples_ms)
    return {
        "mean_ms": round(mean, 3),
        "p50_ms": round(p50, 3),
        "p95_ms": round(p95, 3),
        "p99_ms": round(p99, 3),
        "rps": round(1000.0 / mean, 1) if mean > 0 else 0.0,
    }


def _env_for(
    db_url: str, *, app_env: str = "local", monitor_enabled: str = "true"
) -> dict[str, str]:
    return {
        "APP_ENV": app_env,
        "APP_DEBUG": "false",
        "APP_KEY": generate_key(),
        "DB_URL": db_url,
        "MONITOR_ENABLED": monitor_enabled,
    }


async def run_benchmarks(
    *, warmup: int, iterations: int, db_url: str | None, profile: bool
) -> dict[str, dict[str, float]]:
    results: dict[str, dict[str, float]] = {}

    with tempfile.TemporaryDirectory() as tmp:
        url = db_url or f"sqlite+aiosqlite:///{Path(tmp) / 'bench.db'}"

        # 1. Baseline without MonitorPackage
        opts_base = Options(routes=Routes(web=_routes))
        async with TestClient(opts_base, env=_env_for(url)) as client:
            results["baseline_no_monitor"] = await _measure_get(
                client, "/work", warmup=warmup, iterations=iterations
            )

        # 2. MonitorPackage disabled via MONITOR_ENABLED=false
        opts_mon = Options(routes=Routes(web=_routes), packages=(MonitorPackage(),))
        async with TestClient(opts_mon, env=_env_for(url, monitor_enabled="false")) as client:
            results["monitor_disabled"] = await _measure_get(
                client, "/work", warmup=warmup, iterations=iterations
            )

        # 3-8. MonitorPackage enabled (migrate once)
        async with TestClient(opts_mon, env=_env_for(url)) as client:
            await Migrator(client.app.db, client.app.migrations).run()

            # 3. Paused (monitor.recording=False)
            await client.app.settings.set(MONITOR_RECORDING, False)
            client.app.settings.flush_cache()
            results["monitor_paused"] = await _measure_get(
                client, "/work", warmup=warmup, iterations=iterations
            )

            # 4. Production mode (sample_rate=0.0, aggregates_enabled=True)
            await client.app.settings.set(MONITOR_RECORDING, True)
            await client.app.settings.set(MONITOR_SAMPLE_RATE, 0.0)
            await client.app.settings.set(MONITOR_AGGREGATES_ENABLED, True)
            client.app.settings.flush_cache()
            if profile:
                pr_prod = cProfile.Profile()
                pr_prod.enable()
                results["monitor_prod_aggregates_only"] = await _measure_get(
                    client, "/work", warmup=warmup, iterations=iterations
                )
                pr_prod.disable()
                _print_profile("monitor_prod_aggregates_only", pr_prod)
            else:
                results["monitor_prod_aggregates_only"] = await _measure_get(
                    client, "/work", warmup=warmup, iterations=iterations
                )

            # 5. Full local mode (sample_rate=1.0, aggregates_enabled=True)
            await client.app.settings.set(MONITOR_SAMPLE_RATE, 1.0)
            client.app.settings.flush_cache()
            if profile:
                pr_full = cProfile.Profile()
                pr_full.enable()
                results["monitor_local_full"] = await _measure_get(
                    client, "/work", warmup=warmup, iterations=iterations
                )
                pr_full.disable()
                _print_profile("monitor_local_full", pr_full)
            else:
                results["monitor_local_full"] = await _measure_get(
                    client, "/work", warmup=warmup, iterations=iterations
                )

            # 6-8. Monitor UI pages (with populated DB)
            results["monitor_overview_page"] = await _measure_get(
                client, "/monitor/", warmup=min(warmup, 5), iterations=min(iterations, 40)
            )
            results["monitor_requests_page"] = await _measure_get(
                client, "/monitor/requests", warmup=min(warmup, 5), iterations=min(iterations, 40)
            )
            results["monitor_activity_page"] = await _measure_get(
                client, "/monitor/activity", warmup=min(warmup, 5), iterations=min(iterations, 40)
            )

    return results


def _print_profile(label: str, pr: cProfile.Profile) -> None:
    buf = io.StringIO()
    stats = pstats.Stats(pr, stream=buf).sort_stats("cumulative")
    stats.print_stats(20)
    print(f"\n=== cProfile (top 20 cumulative): {label} ===")
    print(buf.getvalue())


async def run_stress(
    *, total_requests: int, concurrency: int, db_url: str | None
) -> dict[str, Any]:
    """Run a concurrent burst of normal, N+1 heavy, and failing requests + prune."""
    from datetime import timedelta

    from karu import dates

    with tempfile.TemporaryDirectory() as tmp:
        url = db_url or f"sqlite+aiosqlite:///{Path(tmp) / 'stress.db'}"
        opts = Options(routes=Routes(web=_routes), packages=(MonitorPackage(),))

        tracemalloc.start()
        async with TestClient(opts, env=_env_for(url)) as client:
            await Migrator(client.app.db, client.app.migrations).run()
            sem = asyncio.Semaphore(concurrency)
            latencies_ms: list[float] = []
            failures = 0

            async def _one(i: int) -> None:
                nonlocal failures
                async with sem:
                    path = "/boom" if i % 20 == 0 else ("/heavy" if i % 5 == 0 else "/work")
                    t0 = time.perf_counter()
                    resp = await client.get(path)
                    latencies_ms.append((time.perf_counter() - t0) * 1000.0)
                    expected = 500 if path == "/boom" else 200
                    if resp.status_code != expected:
                        failures += 1

            t_start = time.perf_counter()
            await asyncio.gather(*(_one(i) for i in range(total_requests)))
            wall_s = time.perf_counter() - t_start

            # Verify UI still responds quickly under populated DB
            t_ui = time.perf_counter()
            (await client.get("/monitor/")).assert_ok()
            ui_ms = (time.perf_counter() - t_ui) * 1000.0

            # Prune everything via future timestamp
            t_prune = time.perf_counter()
            async with client.scope():
                future = dates.now() + timedelta(hours=1)
                pruned_entries = await prune_before(future)
                pruned_aggregates = await prune_aggregates_before(future)
            prune_ms = (time.perf_counter() - t_prune) * 1000.0

        _current_mem, peak_mem = tracemalloc.get_traced_memory()
        tracemalloc.stop()

    latencies_ms.sort()
    return {
        "total_requests": total_requests,
        "concurrency": concurrency,
        "unexpected_failures": failures,
        "wall_s": round(wall_s, 3),
        "throughput_rps": round(total_requests / wall_s, 1) if wall_s > 0 else 0.0,
        "p50_ms": round(statistics.median(latencies_ms), 2),
        "p95_ms": round(latencies_ms[int(len(latencies_ms) * 0.95)], 2),
        "p99_ms": round(latencies_ms[min(len(latencies_ms) - 1, int(len(latencies_ms) * 0.99))], 2),
        "overview_render_ms": round(ui_ms, 2),
        "pruned_entries": pruned_entries,
        "pruned_aggregates": pruned_aggregates,
        "prune_ms": round(prune_ms, 2),
        "peak_memory_mb": round(peak_mem / (1024 * 1024), 2),
    }


def _print_table(
    results: dict[str, dict[str, float]], baseline: dict[str, Any] | None = None
) -> None:
    print(f"\n{'Scenario':<32} {'mean_ms':>9} {'p50_ms':>9} {'p95_ms':>9} {'p99_ms':>9} {'rps':>9}")
    print("-" * 82)
    for name, m in results.items():
        delta = ""
        if baseline and name in baseline:
            old = baseline[name]["p50_ms"]
            if old > 0:
                pct = ((m["p50_ms"] - old) / old) * 100.0
                delta = f" ({pct:+.1f}%)"
        print(
            f"{name:<32} {m['mean_ms']:>9.3f} {m['p50_ms']:>9.3f} "
            f"{m['p95_ms']:>9.3f} {m['p99_ms']:>9.3f} {m['rps']:>9.1f}{delta}"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark and stress-test karu-monitor.")
    parser.add_argument("--warmup", type=int, default=15)
    parser.add_argument("--iterations", type=int, default=100)
    parser.add_argument("--db-url", type=str, default=None)
    parser.add_argument("--profile", action="store_true")
    parser.add_argument("--stress", action="store_true")
    parser.add_argument("--stress-requests", type=int, default=300)
    parser.add_argument("--stress-concurrency", type=int, default=20)
    parser.add_argument("--save", type=Path, default=None)
    parser.add_argument("--compare", type=Path, default=None)
    args = parser.parse_args()

    results = asyncio.run(
        run_benchmarks(
            warmup=args.warmup,
            iterations=args.iterations,
            db_url=args.db_url,
            profile=args.profile,
        )
    )
    baseline = json.loads(args.compare.read_text()) if args.compare else None
    _print_table(results, baseline)
    if args.save:
        args.save.write_text(json.dumps(results, indent=2))
        print(f"\nSaved results to {args.save}")

    if args.stress:
        stress = asyncio.run(
            run_stress(
                total_requests=args.stress_requests,
                concurrency=args.stress_concurrency,
                db_url=args.db_url,
            )
        )
        print("\n=== Stress Test Summary ===")
        for k, v in stress.items():
            print(f"  {k:<22}: {v}")
        if stress["unexpected_failures"] > 0:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
