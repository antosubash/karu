"""Measure CPU latency of karu.settings hot paths without a network.

uv run python benchmarks/settings_cpu.py
uv run python benchmarks/settings_cpu.py --save before.json
uv run python benchmarks/settings_cpu.py --compare before.json
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import statistics
import tempfile
import time
from pathlib import Path
from typing import Any

from karu import App, Options, Routes, settings
from karu.config import read_testing_env
from karu.crypt import generate_key
from karu.i18n import SetLocale
from karu.routing import Router
from karu.settings import Setting, settings_migration
from karu.web import Request, Response, text


async def _measure_us(fn: Any, *, iterations: int = 200, warmup: int = 20) -> float:
    for _ in range(warmup):
        await fn()
    samples: list[float] = []
    for _ in range(iterations):
        t0 = time.perf_counter_ns()
        await fn()
        samples.append((time.perf_counter_ns() - t0) / 1000.0)
    return statistics.median(samples)


async def _home(_request: Request) -> Response:
    val = await settings.get("site.tagline")
    return text(str(val))


def _routes(router: Router) -> None:
    router.get("/", _home)


async def measure(db_url: str, *, iterations: int = 200) -> dict[str, float]:
    results: dict[str, float] = {}

    # 1. MemorySettingsStore: memoized vs unmemoized
    mem_app = App(
        Options(
            env=read_testing_env({"SETTINGS_STORE": "memory"}),
            settings=(Setting(key="site.tagline", default="Hello"),),
        )
    )
    async with mem_app, mem_app.scope():
        await settings.get("site.tagline")  # warm memo
        results["mem_get_memoized_us"] = await _measure_us(
            lambda: settings.get("site.tagline"), iterations=iterations
        )

        async def _mem_cold() -> None:
            settings.flush_cache()
            await settings.get("site.tagline")

        results["mem_get_cold_us"] = await _measure_us(_mem_cold, iterations=iterations)

    # 2. DatabaseSettingsStore: cold per-request vs memoized vs set()
    db_app = App(
        Options(
            env=read_testing_env(
                {
                    "DB_URL": db_url,
                    "SETTINGS_STORE": "database",
                    "APP_KEY": generate_key(),
                }
            ),
            migrations=(settings_migration(),),
            settings=(Setting(key="site.tagline", default="Hello"),),
            routes=Routes(web=_routes),
            middleware=lambda stacks: stacks.web.append(SetLocale()),
        )
    )
    async with db_app:
        async with db_app.scope():
            await db_app.migrator().run()
            await settings.set("site.tagline", "Fast")

        async with db_app.scope():
            await settings.get("site.tagline")  # warm memo
            results["db_get_memoized_us"] = await _measure_us(
                lambda: settings.get("site.tagline"), iterations=iterations
            )

        async def _db_new_scope() -> None:
            async with db_app.scope():
                await settings.get("site.tagline")

        results["db_get_new_scope_us"] = await _measure_us(_db_new_scope, iterations=iterations)

        async def _db_all_new_scope() -> None:
            async with db_app.scope():
                await settings.all()

        results["db_all_new_scope_us"] = await _measure_us(_db_all_new_scope, iterations=iterations)

        async def _db_set() -> None:
            async with db_app.scope():
                await settings.set("site.tagline", "Updated")

        results["db_set_us"] = await _measure_us(_db_set, iterations=min(iterations, 80))

        # 3. Full ASGI request reading a setting + SetLocale middleware
        scope = {
            "type": "http",
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/",
            "raw_path": b"/",
            "query_string": b"",
            "headers": [(b"host", b"localhost")],
            "client": ("127.0.0.1", 5000),
            "server": ("127.0.0.1", 8000),
        }

        async def _receive() -> dict[str, Any]:
            return {"type": "http.request", "body": b"", "more_body": False}

        async def _send(_msg: Any) -> None:
            return None

        results["http_request_with_db_settings_us"] = await _measure_us(
            lambda: db_app(scope, _receive, _send), iterations=iterations
        )

    return results


def _print(results: dict[str, float], before: dict[str, float] | None) -> None:
    if before is None:
        print(f"{'Benchmark':<34} {'us/op':>10}")
        print("-" * 46)
        for name, val in results.items():
            print(f"{name:<34} {val:>10.1f}")
        return
    print(f"{'Benchmark':<34} {'before':>10} {'after':>10} {'change':>10}")
    print("-" * 68)
    for name, val in results.items():
        prev = before.get(name)
        diff = f"{((val - prev) / prev) * 100:+.1f}%" if prev else "n/a"
        prev_s = f"{prev:.1f}" if prev is not None else "n/a"
        print(f"{name:<34} {prev_s:>10} {val:>10.1f} {diff:>10}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db-url", default="")
    parser.add_argument("--iterations", type=int, default=200)
    parser.add_argument("--save", type=Path, default=None)
    parser.add_argument("--compare", type=Path, default=None)
    args = parser.parse_args()

    if args.db_url:
        results = asyncio.run(measure(args.db_url, iterations=args.iterations))
    else:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "bench_settings.db"
            results = asyncio.run(
                measure(f"sqlite+aiosqlite:///{db_path}", iterations=args.iterations)
            )
            with contextlib.suppress(OSError):
                db_path.unlink()

    before = json.loads(args.compare.read_text()) if args.compare else None
    _print(results, before)
    if args.save is not None:
        args.save.write_text(json.dumps(results, indent=2) + "\n")


if __name__ == "__main__":
    main()
