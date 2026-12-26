"""Measure CPU time, latency, and caching speedups of karu-content hot paths without a network.

    uv run python benchmarks/content_cpu.py
    uv run python benchmarks/content_cpu.py --save before.json
    uv run python benchmarks/content_cpu.py --compare before.json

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

from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu import App, Options, dates, db, orm, services_of
from karu.auth import ModelUsers
from karu.config import read_testing_env
from karu.migrate import Migrator
from karu.testing import call_asgi
from karu_content import Collection, ContentEntry, ContentPackage, ContentTag, anyone
from karu_content.migrations import MIGRATIONS as CONTENT_MIGRATIONS
from karu_content.models import ContentEntryTag
from karu_pages import validate_blocks
from karu_pages.migrations import MIGRATIONS as PAGES_MIGRATIONS
from karu_pages.presets import builtin_presets
from karu_pages.settings import Settings as PagesSettings


class _BenchBase(orm.Model, DeclarativeBase):
    pass


class _BenchUser(_BenchBase):
    __tablename__ = "bench_users"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    email: Mapped[str]
    password: Mapped[str] = mapped_column(default="")
    remember_token_hash: Mapped[str | None] = mapped_column(default=None)

    def auth_id(self) -> int:
        return self.id

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return self.remember_token_hash

    def set_remember_token(self, token: str | None) -> None:
        self.remember_token_hash = token


async def _time_async(
    fn: Callable[[], Awaitable[None]],
    *,
    rounds: int,
    round_seconds: float,
) -> float:
    """Return median microseconds per call across ``rounds``."""
    await fn()
    medians: list[float] = []
    for _ in range(rounds):
        count = 0
        start = time.perf_counter_ns()
        deadline = start + int(round_seconds * 1_000_000_000)
        while time.perf_counter_ns() < deadline or count < 5:
            await fn()
            count += 1
        elapsed_us = (time.perf_counter_ns() - start) / 1000.0
        medians.append(elapsed_us / count)
    return statistics.median(medians)


def _build_app(db_url: str, *, cache_ttl: int) -> App:
    env = read_testing_env(
        {
            "APP_ENV": "production",
            "APP_URL": "http://localhost",
            "DB_URL": db_url,
            "LOG_LEVEL": "error",
        }
    )
    pkg = ContentPackage(
        can_edit=anyone,
        collections=(
            Collection(slug="articles", label="Articles", path="/articles"),
            Collection(slug="news", label="News", path="/news"),
        ),
        cache_ttl=cache_ttl,
        subscribe_throttle=None,
    )
    return App(Options(env=env, packages=(pkg,), users=ModelUsers(_BenchUser)))


async def _seed_data(app: App) -> None:
    async with app.scope():
        await Migrator(app.db, (*PAGES_MIGRATIONS, *CONTENT_MIGRATIONS)).run()
        registry = services_of(PagesSettings).registry
        preset = next(p for p in builtin_presets() if p.name == "landing")
        blocks = validate_blocks(preset.blocks(), registry)
        now = dates.now()
        md_body = (
            "## Performance Architecture\n\n"
            + "\n\n".join(
                f"Paragraph {i} with **bold**, *italic*, `inline_code`, and "
                f"[a link](https://example.com/{i})."
                for i in range(12)
            )
            + "\n\n```python\nasync def handler(request):\n    return await render()\n```\n"
        )
        async with db.session() as session:
            tags = [
                ContentTag(name="Python", slug="python"),
                ContentTag(name="Karu", slug="karu"),
                ContentTag(name="Performance", slug="performance"),
            ]
            session.add_all(tags)
            await session.flush()

            for idx in range(25):
                entry = ContentEntry(
                    collection_slug="articles",
                    title=f"Benchmark Article {idx}",
                    slug=f"bench-article-{idx}",
                    summary=f"Summary for benchmark article {idx}.",
                    body_format="markdown",
                    body_markdown=md_body,
                    blocks=[],
                    fields={},
                    status="published",
                    published_at=now,
                    author_name="Bench Author",
                    reading_minutes=4,
                )
                session.add(entry)
                await session.flush()
                session.add(ContentEntryTag(entry_id=entry.id, tag_id=tags[idx % len(tags)].id))

            session.add(
                ContentEntry(
                    collection_slug="news",
                    title="Visual Benchmark Launch",
                    slug="visual-launch",
                    summary="Built with karu-pages landing blocks.",
                    body_format="blocks",
                    body_markdown="",
                    blocks=blocks,
                    fields={},
                    status="published",
                    published_at=now,
                    author_name="Bench Author",
                    reading_minutes=3,
                )
            )
            await session.flush()


async def measure(
    db_url: str,
    *,
    rounds: int = 5,
    round_seconds: float = 0.25,
) -> dict[str, float]:
    """Measure uncached vs cached vs 304 ETag latencies in microseconds."""
    results: dict[str, float] = {}

    # 1. Seed once and benchmark uncached (cache_ttl=0)
    uncached_app = _build_app(db_url, cache_ttl=0)
    async with uncached_app:
        await _seed_data(uncached_app)

        async def _get(app: App, path: str, headers: dict[str, str] | None = None) -> None:
            res = await call_asgi(app, "GET", path, headers=headers or {})
            if res.status not in (200, 304):
                raise RuntimeError(f"Unexpected {res.status} for {path}")

        results["md_entry_uncached_us"] = await _time_async(
            lambda: _get(uncached_app, "/articles/bench-article-0"),
            rounds=rounds,
            round_seconds=round_seconds,
        )
        results["blocks_entry_uncached_us"] = await _time_async(
            lambda: _get(uncached_app, "/news/visual-launch"),
            rounds=rounds,
            round_seconds=round_seconds,
        )
        results["index_uncached_us"] = await _time_async(
            lambda: _get(uncached_app, "/articles"),
            rounds=rounds,
            round_seconds=round_seconds,
        )
        results["rss_uncached_us"] = await _time_async(
            lambda: _get(uncached_app, "/articles/rss.xml"),
            rounds=rounds,
            round_seconds=round_seconds,
        )
        results["atom_uncached_us"] = await _time_async(
            lambda: _get(uncached_app, "/articles/atom.xml"),
            rounds=rounds,
            round_seconds=round_seconds,
        )

    # 2. Benchmark warm karu.cache hits and 304 Not Modified responses (cache_ttl=300)
    cached_app = _build_app(db_url, cache_ttl=300)
    async with cached_app:
        md_warm = await call_asgi(cached_app, "GET", "/articles/bench-article-0")
        blocks_warm = await call_asgi(cached_app, "GET", "/news/visual-launch")
        index_warm = await call_asgi(cached_app, "GET", "/articles")
        rss_warm = await call_asgi(cached_app, "GET", "/articles/rss.xml")
        atom_warm = await call_asgi(cached_app, "GET", "/articles/atom.xml")
        for warm in (md_warm, blocks_warm, index_warm, rss_warm, atom_warm):
            if warm.status != 200:
                raise RuntimeError(f"Warmup failed with status {warm.status}")

        def _etag(headers: list[tuple[str, str]]) -> str:
            for k, v in headers:
                if k.lower() == "etag":
                    return v
            raise RuntimeError("ETag header missing from cached response")

        md_etag = _etag(md_warm.headers)
        blocks_etag = _etag(blocks_warm.headers)
        index_etag = _etag(index_warm.headers)

        results["md_entry_cached_us"] = await _time_async(
            lambda: _get(cached_app, "/articles/bench-article-0"),
            rounds=rounds,
            round_seconds=round_seconds,
        )
        results["md_entry_304_us"] = await _time_async(
            lambda: _get(cached_app, "/articles/bench-article-0", {"If-None-Match": md_etag}),
            rounds=rounds,
            round_seconds=round_seconds,
        )
        results["blocks_entry_cached_us"] = await _time_async(
            lambda: _get(cached_app, "/news/visual-launch"),
            rounds=rounds,
            round_seconds=round_seconds,
        )
        results["blocks_entry_304_us"] = await _time_async(
            lambda: _get(cached_app, "/news/visual-launch", {"If-None-Match": blocks_etag}),
            rounds=rounds,
            round_seconds=round_seconds,
        )
        results["index_cached_us"] = await _time_async(
            lambda: _get(cached_app, "/articles"),
            rounds=rounds,
            round_seconds=round_seconds,
        )
        results["index_304_us"] = await _time_async(
            lambda: _get(cached_app, "/articles", {"If-None-Match": index_etag}),
            rounds=rounds,
            round_seconds=round_seconds,
        )
        results["rss_cached_us"] = await _time_async(
            lambda: _get(cached_app, "/articles/rss.xml"),
            rounds=rounds,
            round_seconds=round_seconds,
        )
        results["atom_cached_us"] = await _time_async(
            lambda: _get(cached_app, "/articles/atom.xml"),
            rounds=rounds,
            round_seconds=round_seconds,
        )

    return results


def report(current: dict[str, float], baseline: dict[str, float] | None = None) -> str:
    """Format a human-readable benchmark table (with optional baseline delta)."""
    header = (
        f"{'Benchmark':<28} {'Median (µs)':>12} {'Req/s':>10} {'Delta':>10}"
        if baseline
        else f"{'Benchmark':<28} {'Median (µs)':>12} {'Req/s':>10}"
    )
    lines = [header, "-" * len(header)]
    for name, us in current.items():
        rps = 1_000_000.0 / us if us > 0 else 0.0
        if baseline and name in baseline and baseline[name] > 0:
            pct = ((us - baseline[name]) / baseline[name]) * 100.0
            lines.append(f"{name:<28} {us:>12.1f} {rps:>10.0f} {pct:>+9.1f}%")
        else:
            lines.append(f"{name:<28} {us:>12.1f} {rps:>10.0f}")

    pairs = (
        ("Markdown entry", "md_entry_uncached_us", "md_entry_cached_us"),
        ("Visual blocks entry", "blocks_entry_uncached_us", "blocks_entry_cached_us"),
        ("Collection index (25 items)", "index_uncached_us", "index_cached_us"),
        ("RSS 2.0 feed", "rss_uncached_us", "rss_cached_us"),
        ("Atom 1.0 feed", "atom_uncached_us", "atom_cached_us"),
    )
    lines.append("")
    lines.append("Cache speedups:")
    for label, uncached_k, cached_k in pairs:
        if uncached_k in current and cached_k in current and current[cached_k] > 0:
            speedup = current[uncached_k] / current[cached_k]
            lines.append(
                f"  {label:<28} {speedup:>5.1f}x faster "
                f"({current[uncached_k]:.0f} µs -> {current[cached_k]:.0f} µs)"
            )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark karu-content SSR and caching.")
    parser.add_argument("--db-url", default="", help="Database URL (default: temp SQLite file)")
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--round-seconds", type=float, default=0.25)
    parser.add_argument("--save", type=Path, default=None)
    parser.add_argument("--compare", type=Path, default=None)
    args = parser.parse_args()

    if args.db_url:
        results = asyncio.run(
            measure(args.db_url, rounds=args.rounds, round_seconds=args.round_seconds)
        )
    else:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_url = f"sqlite:///{Path(tmpdir) / 'bench.db'}"
            results = asyncio.run(
                measure(db_url, rounds=args.rounds, round_seconds=args.round_seconds)
            )

    baseline = (
        json.loads(args.compare.read_text(encoding="utf-8"))
        if args.compare and args.compare.exists()
        else None
    )
    print(report(results, baseline))
    if args.save is not None:
        args.save.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
