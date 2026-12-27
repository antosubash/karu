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


async def test_sitemap_and_redirect_are_cached_and_invalidated(tmp_path: Path) -> None:
    """Sitemap XML and slug redirects hit karu.cache on repeat requests and invalidate on change."""
    from sqlalchemy import event

    from karu_pages.caching import bump_page_cache_generation
    from karu_pages.models import PageRedirect

    env = read_testing_env({"DB_URL": f"sqlite:///{tmp_path / 'cache_test.db'}"})
    app = App(Options(env=env, packages=(PagesPackage(can_edit=anyone),), users=ModelUsers(User)))
    async with app:
        async with app.scope():
            await Migrator(app.db, MIGRATIONS).run()
            async with db.session() as session:
                session.add(
                    Page(
                        title="Alpha",
                        slug="alpha",
                        description="Alpha page",
                        status="published",
                        blocks=[],
                    )
                )
                session.add(
                    PageRedirect(
                        locale="en", from_slug="old-alpha", to_slug="alpha", status_code=301
                    )
                )

        first_sm = await call_asgi(app, "GET", "/pages/sitemap.xml")
        assert first_sm.status == 200
        assert "/pages/alpha" in first_sm.text

        first_redir = await call_asgi(app, "GET", "/pages/old-alpha")
        assert first_redir.status == 301

        executed = 0

        def _count(*_: object, **__: object) -> None:
            nonlocal executed
            executed += 1

        engine = app.db.primary_engine.sync_engine
        event.listen(engine, "before_cursor_execute", _count)
        try:
            second_sm = await call_asgi(app, "GET", "/pages/sitemap.xml")
            second_redir = await call_asgi(app, "GET", "/pages/old-alpha")
        finally:
            event.remove(engine, "before_cursor_execute", _count)

        assert second_sm.status == 200
        assert second_redir.status == 301
        assert executed == 0

        # Adding a non-default locale page and bumping the generation invalidates sitemap
        async with app.scope():
            async with db.session() as session:
                session.add(
                    Page(
                        title="Beta ES",
                        slug="beta",
                        locale="es",
                        description="Beta",
                        status="published",
                        blocks=[],
                    )
                )
            await bump_page_cache_generation()

        refreshed = await call_asgi(app, "GET", "/pages/sitemap.xml")
        assert refreshed.status == 200
        assert "/pages/beta?locale=es" in refreshed.text


async def test_cached_redirects_invalidate_on_draft_claim_and_chain_flatten() -> None:
    """Creating a draft claiming a redirected slug or flattening a redirect chain clears cache."""
    from karu.testing import TestClient
    from pages_app import app_options, create_user

    from karu_pages.models import PageRedirect

    opts = app_options(PagesPackage(can_edit=anyone))
    async with TestClient(opts) as client, client.refresh_database():
        editor = await create_user(client)
        async with db.session() as session:
            session.add_all(
                [
                    PageRedirect(locale="en", from_slug="promo", to_slug="sale", status_code=301),
                    PageRedirect(locale="es", from_slug="a", to_slug="b", status_code=301),
                    Page(title="C", slug="c", locale="es", blocks=[]),
                ]
            )

        # Warm both redirect caches
        (await client.get("/pages/promo")).assert_status(301)
        (await client.get("/pages/a?locale=es")).assert_status(301)

        client.acting_as(editor)
        with client.without_csrf():
            # 1. Creating a draft page claiming "promo" clears the cached redirect -> 404
            (
                await client.post(
                    "/builder/new",
                    data={"title": "Promo", "slug": "promo", "locale": "en", "description": ""},
                )
            ).assert_status(303)
            (await client.get("/pages/promo")).assert_status(404)

            # 2. Creating redirect b -> c in non-default locale flattens a -> c and clears cached a
            (
                await client.post(
                    "/builder/redirects",
                    data={"from_slug": "b", "to_slug": "c", "locale": "es", "status_code": "301"},
                )
            ).assert_status(303)
            res = await client.get("/pages/a?locale=es")
            res.assert_status(301)
            assert res.headers["location"] == "/pages/c?locale=es"

            # 3. So does a copy of a page whose slug was a redirect
            async with db.session() as session:
                about = Page(title="About", slug="about", description="", blocks=[])
                session.add_all(
                    [about, PageRedirect(locale="en", from_slug="about-copy", to_slug="sale")]
                )
            (await client.get("/pages/about-copy")).assert_status(301)
            (await client.post(f"/builder/{about.id}/duplicate")).assert_status(303)
            (await client.get("/pages/about-copy")).assert_status(404)
