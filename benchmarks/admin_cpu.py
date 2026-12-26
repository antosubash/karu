"""Measure latency of karu-admin hot paths without a network.

    uv run python benchmarks/admin_cpu.py
    uv run python benchmarks/admin_cpu.py --save before.json
    uv run python benchmarks/admin_cpu.py --compare before.json

Uses a temporary SQLite database by default, or ``--db-url`` for PostgreSQL.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import statistics
import tempfile
import time
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu import Options, dates, db, orm, services_of
from karu.auth import ModelUsers
from karu.config import read_testing_env
from karu.crypt import generate_key
from karu.migrate import Migration, Migrator
from karu.schema import Blueprint, Schema
from karu.testing import TestClient
from karu_admin import AdminPackage, Resource, anyone
from karu_admin.migrations import MIGRATIONS as ADMIN_MIGRATIONS
from karu_admin.settings import Settings as AdminSettings


class _Base(orm.Model, DeclarativeBase):
    pass


class _User(orm.Timestamps, _Base):
    __tablename__ = "bench_admin_users"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]
    email: Mapped[str]
    password: Mapped[str] = mapped_column(info=orm.HIDDEN, default="x")
    remember_token_hash: Mapped[str | None] = mapped_column(info=orm.HIDDEN, default=None)

    def auth_id(self) -> int:
        return self.id

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return self.remember_token_hash

    def set_remember_token(self, token: str | None) -> None:
        self.remember_token_hash = token


class _Category(_Base):
    __tablename__ = "bench_admin_categories"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]


class _Article(_Base):
    __tablename__ = "bench_admin_articles"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    category_id: Mapped[int] = mapped_column(sa.ForeignKey("bench_admin_categories.id"))
    title: Mapped[str]
    status: Mapped[str] = mapped_column(default="published")


async def _create_tables(schema: Schema) -> None:
    def _users(t: Blueprint) -> None:
        t.id()
        t.string("name")
        t.string("email").unique()
        t.string("password")
        t.string("remember_token_hash").nullable()
        t.timestamps_tz()

    def _categories(t: Blueprint) -> None:
        t.id()
        t.string("name")

    def _articles(t: Blueprint) -> None:
        t.id()
        t.big_integer("category_id").index()
        t.string("title")
        t.string("status", 32).index()

    await schema.create("bench_admin_users", _users)
    await schema.create("bench_admin_categories", _categories)
    await schema.create("bench_admin_articles", _articles)


async def _median_us(client: TestClient, path: str, *, iterations: int) -> float:
    res = await client.get(path, headers={"accept": "text/html"})
    if res.status_code != 200:
        raise RuntimeError(f"GET {path} answered {res.status_code}")
    samples: list[float] = []
    for _ in range(iterations):
        t0 = time.perf_counter_ns()
        res = await client.get(path, headers={"accept": "text/html"})
        samples.append((time.perf_counter_ns() - t0) / 1000.0)
        if res.status_code != 200:
            raise RuntimeError(f"GET {path} answered {res.status_code}")
    return statistics.median(samples)


async def measure(
    db_url: str,
    *,
    rows: int = 500,
    categories: int = 50,
    iterations: int = 15,
) -> dict[str, float]:
    """Measure karu-admin dashboard, list, search, FK edit form, and history in microseconds."""
    env = read_testing_env(
        {
            "APP_ENV": "production",
            "APP_KEY": generate_key(),
            "DB_URL": db_url,
            "SESSION_SECURE_COOKIE": "false",
            "LOG_LEVEL": "error",
        }
    )
    pkg = AdminPackage(
        can_enter=anyone,
        can_operate=anyone,
        resources=(
            Resource(_User, search=(_User.name, _User.email)),
            Resource(_Category, search=(_Category.name,)),
            Resource(_Article, search=(_Article.title,), can_edit=anyone),
        ),
    )
    opts = Options(
        env=env,
        packages=(pkg,),
        users=ModelUsers(_User, remember_token_col="remember_token_hash"),  # noqa: S106
        migrations=(Migration(name="m1_bench_admin", up=_create_tables),),
    )
    with Path(os.devnull).open("w") as nowhere, contextlib.redirect_stderr(nowhere):
        async with TestClient(opts) as client:
            app = client.app
            async with app.scope():
                await Migrator(app.db, (*opts.migrations, *ADMIN_MIGRATIONS)).run()
                async with db.session() as session:
                    ada = _User(name="Ada", email="ada@example.com")
                    session.add(ada)
                    await session.flush()
                await app.db.table("bench_admin_categories").insert_many(
                    [{"name": f"Category {i}"} for i in range(1, categories + 1)]
                )
                articles: list[dict[str, Any]] = [
                    {
                        "category_id": (i % categories) + 1,
                        "title": f"Article {i} {'special' if i % 25 == 0 else 'regular'}",
                        "status": "published" if i % 2 == 0 else "draft",
                    }
                    for i in range(1, rows + 1)
                ]
                for start in range(0, len(articles), 500):
                    await app.db.table("bench_admin_articles").insert_many(
                        articles[start : start + 500]
                    )
                now_iso = dates.now().isoformat()
                changes = [
                    {
                        "made_at": now_iso,
                        "action": "updated",
                        "target": f"article:{i}",
                        "section": "bench-admin-articles",
                        "fields": "title",
                        "user_id": str(ada.id),
                        "user_name": "Ada",
                    }
                    for i in range(rows)
                ]
                for start in range(0, len(changes), 500):
                    await app.db.table("admin_changes").insert_many(changes[start : start + 500])
                sec_names = list(services_of(AdminSettings).sections.keys())
                article_sec = next(s for s in sec_names if "article" in s)

            client.acting_as(ada)
            return {
                "dashboard_us": await _median_us(client, "/admin", iterations=iterations),
                "list_page1_us": await _median_us(
                    client, f"/admin/data/{article_sec}", iterations=iterations
                ),
                "list_search_us": await _median_us(
                    client, f"/admin/data/{article_sec}?q=special", iterations=iterations
                ),
                "edit_form_fk_us": await _median_us(
                    client, f"/admin/data/{article_sec}/edit/1", iterations=iterations
                ),
                "history_us": await _median_us(client, "/admin/history", iterations=iterations),
            }


def report(results: dict[str, float], before: dict[str, float]) -> str:
    header = f"{'Benchmark':24}{'us/request':>12}" + (
        f"{'before':>12}{'change':>10}" if before else ""
    )
    lines = [header, "-" * len(header)]
    for name, value in results.items():
        line = f"{name:24}{value:12.1f}"
        if name in before and before[name] != 0:
            line += f"{before[name]:12.1f}{(value / before[name] - 1) * 100:+9.1f}%"
        lines.append(line)
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("--db-url", help="e.g. postgresql://user:secret@localhost/scratch")
    parser.add_argument("--rows", type=int, default=500)
    parser.add_argument("--iterations", type=int, default=15)
    parser.add_argument("--save", type=Path, help="write the results to this JSON file")
    parser.add_argument("--compare", type=Path, help="show the change since this saved file")
    options = parser.parse_args()
    before = json.loads(options.compare.read_text()) if options.compare else {}
    with tempfile.TemporaryDirectory() as folder:
        results = asyncio.run(
            measure(
                options.db_url or f"sqlite:///{folder}/admin_bench.db",
                rows=options.rows,
                iterations=options.iterations,
            )
        )
    print(report(results, before))
    if options.save:
        options.save.write_text(json.dumps(results, indent=2) + "\n")


if __name__ == "__main__":
    main()
