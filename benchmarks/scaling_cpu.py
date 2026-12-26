"""Measure Karu scaling with large route tables, large DB tables, and multi-package boot.

    uv run python benchmarks/scaling_cpu.py
    uv run python benchmarks/scaling_cpu.py --save before.json
    uv run python benchmarks/scaling_cpu.py --compare before.json

Uses a temporary SQLite database by default, or ``--db-url`` for PostgreSQL.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import tempfile
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu import App, Options, Routes, db, orm
from karu.config import read_testing_env
from karu.pagination import cursor_paginate_query, paginate_query
from karu.routing import Router
from karu.schema import Schema
from karu.testing import call_asgi
from karu.web import Request, Response, json_response


class _Base(orm.Model, DeclarativeBase):
    pass


class _Record(_Base):
    __tablename__ = "karu_scale_bench"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    category: Mapped[str]
    title: Mapped[str]


async def _median_us(fn: Callable[[], Awaitable[Any]], *, iterations: int) -> float:
    await fn()
    samples: list[float] = []
    for _ in range(iterations):
        t0 = time.perf_counter_ns()
        await fn()
        samples.append((time.perf_counter_ns() - t0) / 1000.0)
    return statistics.median(samples)


async def measure(
    db_url: str,
    *,
    route_count: int = 500,
    row_count: int = 2000,
    iterations: int = 40,
) -> dict[str, float]:
    """Measure large-router boot/dispatch and large-table query/pagination latencies."""
    results: dict[str, float] = {}

    async def ok(request: Request) -> Response:
        del request
        return json_response({"ok": True})

    async def param_ok(request: Request) -> Response:
        return json_response({"id": request.path_value("item_id")})

    def make_routes(router: Router) -> None:
        for i in range(route_count // 2):
            router.get(f"/static/group{i % 20}/item{i}", ok).name(f"s{i}")
            router.get(f"/dyn/group{i % 20}/{{item_id}}/action{i}", param_ok).name(f"d{i}")

    t0 = time.perf_counter()
    router_app = App(
        Options(
            env=read_testing_env({"APP_ENV": "production", "LOG_LEVEL": "error"}),
            routes=Routes(api=make_routes),
        )
    )
    results[f"router_boot_{route_count}_ms"] = (time.perf_counter() - t0) * 1000.0

    async with router_app:
        last = (route_count // 2) - 1
        static_path = f"/api/static/group{last % 20}/item{last}"
        param_path = f"/api/dyn/group{last % 20}/42/action{last}"
        miss_path = "/api/does/not/exist/at/all"

        async def _check(path: str, expected: int) -> None:
            res = await call_asgi(router_app, "GET", path)
            if res.status != expected:
                raise RuntimeError(f"GET {path} -> {res.status} (expected {expected})")

        results[f"router_static_{route_count}_us"] = await _median_us(
            lambda: _check(static_path, 200), iterations=iterations
        )
        results[f"router_param_{route_count}_us"] = await _median_us(
            lambda: _check(param_path, 200), iterations=iterations
        )
        results[f"router_404_{route_count}_us"] = await _median_us(
            lambda: _check(miss_path, 404), iterations=iterations
        )

    db_app = App(Options(env=read_testing_env({"DB_URL": db_url, "LOG_LEVEL": "error"})))
    async with db_app, db_app.scope():
        schema = Schema(db_app.db)
        await schema.create(
            "karu_scale_bench",
            lambda t: (t.id(), t.string("category", 32).index(), t.string("title", 120)),
        )
        try:
            rows = [{"category": f"cat_{i % 10}", "title": f"Record {i}"} for i in range(row_count)]
            for start in range(0, row_count, 500):
                await db_app.db.table("karu_scale_bench").insert_many(rows[start : start + 500])

            mid_id = max(1, row_count // 2)
            deep_page = max(1, (row_count // 25) - 2)

            async def _pk_orm() -> Any:
                async with db.session(read_only=True) as session:
                    return await session.get(_Record, mid_id)

            first_cur = await cursor_paginate_query(
                db_app.db.table("karu_scale_bench")
                .where("id", ">=", max(1, row_count - 50))
                .order_by("id"),
                per_page=25,
            )

            results[f"table_pk_qb_{row_count}_us"] = await _median_us(
                lambda: db_app.db.table("karu_scale_bench").where("id", mid_id).first(),
                iterations=iterations,
            )
            results[f"table_pk_orm_{row_count}_us"] = await _median_us(
                _pk_orm, iterations=iterations
            )
            results[f"paginate_deep_{row_count}_us"] = await _median_us(
                lambda: paginate_query(
                    db_app.db.table("karu_scale_bench").order_by("id"),
                    page=deep_page,
                    per_page=25,
                ),
                iterations=iterations,
            )
            results[f"cursor_deep_{row_count}_us"] = await _median_us(
                lambda: cursor_paginate_query(
                    db_app.db.table("karu_scale_bench").order_by("id"),
                    per_page=25,
                    cursor=first_cur.next_cursor,
                ),
                iterations=iterations,
            )
        finally:
            await schema.drop("karu_scale_bench")

    return results


def report(results: dict[str, float], before: dict[str, float]) -> str:
    header = f"{'Benchmark':28}{'value':>12}" + (f"{'before':>12}{'change':>10}" if before else "")
    lines = [header, "-" * len(header)]
    for name, value in results.items():
        line = f"{name:28}{value:12.1f}"
        if name in before and before[name] != 0:
            line += f"{before[name]:12.1f}{(value / before[name] - 1) * 100:+9.1f}%"
        lines.append(line)
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("--db-url", help="e.g. postgresql://user:secret@localhost/scratch")
    parser.add_argument("--routes", type=int, default=500)
    parser.add_argument("--rows", type=int, default=2000)
    parser.add_argument("--iterations", type=int, default=40)
    parser.add_argument("--save", type=Path, help="write the results to this JSON file")
    parser.add_argument("--compare", type=Path, help="show the change since this saved file")
    options = parser.parse_args()
    before = json.loads(options.compare.read_text()) if options.compare else {}
    with tempfile.TemporaryDirectory() as folder:
        results = asyncio.run(
            measure(
                options.db_url or f"sqlite:///{folder}/scaling_bench.db",
                route_count=options.routes,
                row_count=options.rows,
                iterations=options.iterations,
            )
        )
    print(report(results, before))
    if options.save:
        options.save.write_text(json.dumps(results, indent=2) + "\n")


if __name__ == "__main__":
    main()
