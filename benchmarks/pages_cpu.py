"""Measure CPU time, latency, and throughput of karu-pages hot paths without a network.

    uv run python benchmarks/pages_cpu.py --save before.json
    uv run python benchmarks/pages_cpu.py --compare before.json

Uses a temporary SQLite database by default, or ``--db-url`` for PostgreSQL.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import math
import os
import statistics
import tempfile
import time
from collections.abc import Awaitable, Callable, MutableMapping
from pathlib import Path
from typing import Any

from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu import App, Options, db, orm, services_of
from karu.auth import ModelUsers
from karu.config import read_testing_env
from karu.migrate import Migrator
from karu.testing import call_asgi
from karu_pages import (
    Page,
    PagesPackage,
    anyone,
    dumps_bundle,
    export_bundle,
    import_bundle,
    render_blocks,
    restore_batch,
    validate_blocks,
)
from karu_pages.migrations import MIGRATIONS
from karu_pages.presets import builtin_presets
from karu_pages.settings import Settings


class _BenchBase(orm.Model, DeclarativeBase):
    pass


class _BenchUser(_BenchBase):
    __tablename__ = "bench_users"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    email: Mapped[str]
    password: Mapped[str] = mapped_column(default="")

    def auth_id(self) -> int:
        return self.id

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return None

    def set_remember_token(self, token: str | None) -> None:
        del token


ROUNDS = 8
ROUND_SECONDS = 0.2


def _make_heavy_blocks(count: int = 50) -> list[dict[str, Any]]:
    """Build a realistic nested page with ~count blocks across built-in components."""
    blocks: list[dict[str, Any]] = [
        {
            "id": "hero_1",
            "type": "hero",
            "props": {
                "eyebrow": "Benchmark",
                "heading": "High-throughput server-rendered pages",
                "subheading": "Measured end-to-end across routing, DB, validation, and Jinja2.",
                "primary_label": "Get started",
                "primary_url": "/docs",
                "secondary_label": "Pricing",
                "secondary_url": "/pricing",
                "align": "center",
                "theme": "accent",
            },
        },
        {
            "id": "map_1",
            "type": "map",
            "props": {
                "heading": "Vienna HQ",
                "latitude": 48.2082,
                "longitude": 16.3738,
                "zoom": 13,
                "style": "osm",
                "markers": [
                    {
                        "title": "Vienna Office",
                        "description": "Stephansplatz 1",
                        "lat": 48.2082,
                        "lng": 16.3738,
                    }
                ],
            },
        },
    ]
    idx = 2
    while idx < count:
        blocks.append(
            {
                "id": f"sec_{idx}",
                "type": "section",
                "props": {"theme": "muted" if idx % 2 else "default", "padding": "md"},
                "slots": {
                    "children": [
                        {
                            "id": f"hd_{idx}",
                            "type": "heading",
                            "props": {"text": f"Section {idx}", "level": "h2"},
                        },
                        {
                            "id": f"txt_{idx}",
                            "type": "text",
                            "props": {
                                "body": (
                                    "First paragraph of body copy.\n\n"
                                    "Second paragraph with realistic length for SSR rendering."
                                )
                            },
                        },
                        {
                            "id": f"cards_{idx}",
                            "type": "cards",
                            "props": {
                                "heading": f"Highlights {idx}",
                                "columns": "3",
                                "items": [
                                    {"title": "Fast", "body": "Sub-millisecond dispatch."},
                                    {"title": "Safe", "body": "Strict CSP and URL validation."},
                                    {"title": "Extensible", "body": "Cross-package components."},
                                ],
                            },
                        },
                    ]
                },
            }
        )
        idx += 4
    return blocks


def _request_scope(path: str) -> dict[str, Any]:
    return {
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [(b"host", b"localhost")],
        "client": ("127.0.0.1", 5000),
        "server": ("127.0.0.1", 8000),
    }


async def _send_get(app: App, path: str, *, expected_status: int = 200) -> None:
    async def receive() -> MutableMapping[str, Any]:
        return {"type": "http.request", "body": b""}

    async def send(message: MutableMapping[str, Any]) -> None:
        if message["type"] == "http.response.start" and message["status"] != expected_status:
            raise RuntimeError(
                f"GET {path} answered {message['status']}, expected {expected_status}"
            )

    await app(_request_scope(path), receive, send)


async def _bench_cpu_us(
    fn: Callable[[], Awaitable[Any]],
    *,
    rounds: int = ROUNDS,
    round_seconds: float = ROUND_SECONDS,
    min_count: int = 10,
) -> float:
    """Return CPU microseconds per operation in the fastest round."""
    count = min_count
    while True:
        t0 = time.process_time()
        for _ in range(count):
            await fn()
        spent = time.process_time() - t0
        if spent >= round_seconds or count >= 10_000:
            break
        count = (
            count * 2 if spent == 0 else max(count + 1, math.ceil(count * round_seconds / spent))
        )

    times: list[float] = []
    for _ in range(rounds):
        t0 = time.process_time()
        for _ in range(count):
            await fn()
        times.append(time.process_time() - t0)
    return min(times) / count * 1e6


async def _bench_wall_ms(fn: Callable[[], Awaitable[Any]], *, iterations: int = 5) -> float:
    """Return median wall-clock milliseconds for heavier bulk operations."""
    await fn()  # warmup
    samples: list[float] = []
    for _ in range(iterations):
        t0 = time.perf_counter()
        await fn()
        samples.append((time.perf_counter() - t0) * 1000.0)
    return statistics.median(samples)


async def measure(
    db_url: str, *, rounds: int = ROUNDS, round_seconds: float = ROUND_SECONDS
) -> dict[str, float]:
    """Run all karu-pages benchmarks and return metric -> microseconds (or req/s)."""
    env = read_testing_env(
        {
            "APP_ENV": "production",
            "APP_URL": "http://localhost",
            "DB_URL": db_url,
            "LOG_CHANNEL": "stderr",
            "LOG_LEVEL": "warning",
        }
    )
    with Path(os.devnull).open("w") as nowhere, contextlib.redirect_stderr(nowhere):
        app = App(
            Options(
                env=env,
                packages=(PagesPackage(can_edit=anyone),),
                users=ModelUsers(_BenchUser),
            )
        )
        async with app:
            async with app.scope():
                await Migrator(app.db, MIGRATIONS).run()

                landing_preset = next(p for p in builtin_presets() if p.name == "landing")
                registry = services_of(Settings).registry
                landing_blocks = validate_blocks(landing_preset.blocks(), registry)
                heavy_blocks = validate_blocks(_make_heavy_blocks(50), registry)

                async with db.session() as session:
                    session.add(
                        Page(
                            title="Landing Page",
                            slug="landing",
                            description="Standard landing page",
                            status="published",
                            blocks=landing_blocks,
                        )
                    )
                    session.add(
                        Page(
                            title="Heavy Page",
                            slug="heavy",
                            description="50-block rich page with Map",
                            status="published",
                            blocks=heavy_blocks,
                        )
                    )
                    for i in range(48):
                        session.add(
                            Page(
                                title=f"Catalog Page {i}",
                                slug=f"catalog-{i:03d}",
                                description=f"Bulk page {i}",
                                status="published",
                                blocks=landing_blocks,
                            )
                        )
                    await session.flush()

            results: dict[str, float] = {}

            # 1. Public HTTP SSR routes
            results["GET /pages/landing (us)"] = await _bench_cpu_us(
                lambda: _send_get(app, "/pages/landing"),
                rounds=rounds,
                round_seconds=round_seconds,
            )
            results["GET /pages/heavy 50blk (us)"] = await _bench_cpu_us(
                lambda: _send_get(app, "/pages/heavy"),
                rounds=rounds,
                round_seconds=round_seconds,
            )
            results["GET /pages/missing 404 (us)"] = await _bench_cpu_us(
                lambda: _send_get(app, "/pages/does-not-exist", expected_status=404),
                rounds=rounds,
                round_seconds=round_seconds,
            )

            # 2. Pure block validation & render_blocks
            async with app.scope():
                results["validate_blocks 50blk (us)"] = await _bench_cpu_us(
                    lambda: _sync_to_async(validate_blocks, heavy_blocks, registry),
                    rounds=rounds,
                    round_seconds=round_seconds,
                )
                results["render_blocks landing (us)"] = await _bench_cpu_us(
                    lambda: render_blocks(landing_blocks, editing=False, registry=registry),
                    rounds=rounds,
                    round_seconds=round_seconds,
                )
                results["render_blocks 50blk (us)"] = await _bench_cpu_us(
                    lambda: render_blocks(heavy_blocks, editing=False, registry=registry),
                    rounds=rounds,
                    round_seconds=round_seconds,
                )
                results["render_blocks edit 50 (us)"] = await _bench_cpu_us(
                    lambda: render_blocks(heavy_blocks, editing=True, registry=registry),
                    rounds=rounds,
                    round_seconds=round_seconds,
                )

                # 3. Export, dry-run diff, live import + auto-snapshot, and rollback (50 pages)
                results["export_bundle 50pg (ms)"] = await _bench_wall_ms(lambda: export_bundle())
                bundle = await export_bundle()
                modified = json.loads(dumps_bundle(bundle))
                for idx, entry in enumerate(modified["pages"][:25]):
                    entry["title"] = f"{entry['title']} (Synced)"
                    entry["description"] = f"Updated {idx}"
                modified_json = dumps_bundle(modified)

                results["import dry_run 50pg (ms)"] = await _bench_wall_ms(
                    lambda: import_bundle(modified_json, dry_run=True)
                )

                # Measure real import (25 updates w/ auto-snapshots) + immediate batch rollback
                imp_samples: list[float] = []
                rb_samples: list[float] = []
                for _ in range(4):
                    t0 = time.perf_counter()
                    rep = await import_bundle(modified_json, note="Bench sync")
                    imp_samples.append((time.perf_counter() - t0) * 1000.0)
                    if rep.batch_id is None:
                        raise RuntimeError("Expected batch_id during import benchmark")
                    t1 = time.perf_counter()
                    await restore_batch(rep.batch_id)
                    rb_samples.append((time.perf_counter() - t1) * 1000.0)
                results["import+snap 25upd (ms)"] = statistics.median(imp_samples)
                results["restore_batch 25pg (ms)"] = statistics.median(rb_samples)

            # 4. Concurrent public throughput (20 concurrent callers x 10 waves = 200 requests)
            t0 = time.perf_counter()
            for _ in range(10):
                resps = await asyncio.gather(
                    *(call_asgi(app, "GET", "/pages/landing") for _ in range(20))
                )
                if any(r.status != 200 for r in resps):
                    raise RuntimeError("Unexpected status during concurrency benchmark")
            elapsed = time.perf_counter() - t0
            results["concurrent 20x landing (req/s)"] = 200.0 / elapsed

            return results


async def _sync_to_async(fn: Callable[..., Any], *args: Any) -> Any:
    return fn(*args)


def report(results: dict[str, float], before: dict[str, float]) -> str:
    lines = [f"{'Benchmark':32}{'value':>12}" + (f"{'before':>12}{'change':>10}" if before else "")]
    lines.append("-" * (54 if before else 44))
    for name, value in results.items():
        line = f"{name:32}{value:12.1f}"
        if name in before and before[name] != 0:
            line += f"{before[name]:12.1f}{(value / before[name] - 1) * 100:+9.1f}%"
        lines.append(line)
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("--db-url", help="e.g. postgresql://user:secret@localhost/scratch")
    parser.add_argument("--save", type=Path, help="save results JSON to this path")
    parser.add_argument("--compare", type=Path, help="compare against saved JSON")
    options = parser.parse_args()
    before = json.loads(options.compare.read_text()) if options.compare else {}
    with tempfile.TemporaryDirectory() as folder:
        results = asyncio.run(measure(options.db_url or f"sqlite:///{folder}/pages_bench.db"))
    print(report(results, before))
    if options.save:
        options.save.write_text(json.dumps(results, indent=2) + "\n")


if __name__ == "__main__":
    main()
