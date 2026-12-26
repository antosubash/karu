"""Caching correctness, ETag/304, invalidation, and benchmark tests for karu-content."""

from __future__ import annotations

import runpy
from pathlib import Path

from content_app import (
    Browser,
    app_options,
    create_entry_via_studio,
    create_user,
    sign_in,
)

from karu_content import ContentPackage, anyone
from karu_content.caching import current_generation

_CONTENT_BENCHMARK = Path(__file__).parents[3] / "benchmarks" / "content_cpu.py"


async def test_public_cache_etag_304_and_invalidation() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)

        entry_id = await create_entry_via_studio(
            client,
            token,
            collection_slug="articles",
            title="Cached Article",
            body_markdown="Original cached body.",
            publish=True,
        )

        # First request warms cache and sets ETag + Cache-Control
        r1 = await client.get("/articles/cached-article")
        r1.assert_ok()
        r1.assert_see("Original cached body.")
        etag = r1.headers.get("etag")
        assert etag and etag.startswith('W/"')
        assert "max-age=" in r1.headers.get("cache-control", "")

        # Matching If-None-Match returns 304 Not Modified with empty body
        r304 = await client.get("/articles/cached-article", headers={"If-None-Match": etag})
        assert r304.status_code == 304
        assert r304.text == ""

        # Collection index and RSS/Atom feeds also return ETag and 304
        idx = await client.get("/articles")
        idx.assert_ok()
        idx_etag = idx.headers["etag"]
        idx_304 = await client.get("/articles", headers={"If-None-Match": idx_etag})
        assert idx_304.status_code == 304

        rss = await client.get("/articles/rss.xml")
        rss.assert_ok()
        rss_304 = await client.get(
            "/articles/rss.xml", headers={"If-None-Match": rss.headers["etag"]}
        )
        assert rss_304.status_code == 304

        # Updating the entry bumps generation and immediately invalidates cached HTML & ETag
        async with client.app.scope():
            gen_before = await current_generation()

        upd = await client.post(
            f"/content-studio/entries/{entry_id}",
            data={
                "_token": token,
                "title": "Cached Article Updated",
                "slug": "cached-article",
                "body_format": "markdown",
                "body_markdown": "Fresh updated body.",
            },
        )
        assert upd.status_code == 303

        async with client.app.scope():
            gen_after = await current_generation()
        assert gen_after > gen_before

        # Old ETag no longer returns 304; fresh HTML is served immediately
        r2 = await client.get("/articles/cached-article", headers={"If-None-Match": etag})
        r2.assert_ok()
        r2.assert_see("Fresh updated body.")
        assert r2.headers["etag"] != etag

        # Unpublishing invalidates cache so the entry returns 404 immediately
        unpub = await client.post(
            f"/content-studio/entries/{entry_id}/unpublish",
            data={"_token": token},
        )
        assert unpub.status_code == 303
        (await client.get("/articles/cached-article")).assert_not_found()


async def test_uncacheable_block_skips_page_cache() -> None:
    """Visual entries containing a cache=False block (like content-feed) are never cached."""
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)

        entry_id = await create_entry_via_studio(
            client,
            token,
            collection_slug="news",
            title="Live Feed Hub",
            body_format="blocks",
            publish=True,
        )
        put_res = await client.put(
            f"/content-studio/entries/{entry_id}/blocks",
            headers={"X-CSRF-Token": token},
            json={
                "blocks": [
                    {
                        "id": "cf1",
                        "type": "content-feed",
                        "props": {"heading": "Dynamic", "collection": "articles", "limit": 5},
                        "slots": {},
                    }
                ]
            },
        )
        put_res.assert_ok()

        res = await client.get("/news/live-feed-hub")
        res.assert_ok()
        assert "no-cache" in res.headers.get("cache-control", "")


async def test_cache_ttl_zero_disables_caching() -> None:
    pkg = ContentPackage(can_edit=anyone, cache_ttl=0, subscribe_throttle=None)
    async with Browser(app_options(pkg)) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        await create_entry_via_studio(
            client,
            token,
            collection_slug="articles",
            title="Uncached Post",
            publish=True,
        )
        res = await client.get("/articles/uncached-post")
        res.assert_ok()
        assert "no-cache" in res.headers.get("cache-control", "")


async def test_the_content_benchmark_script_runs(tmp_path: Path) -> None:
    """Verify benchmarks/content_cpu.py runs cleanly and shows positive cache speedup."""
    benchmark = runpy.run_path(str(_CONTENT_BENCHMARK))
    results = await benchmark["measure"](
        f"sqlite:///{tmp_path / 'bench.db'}", rounds=1, round_seconds=0.02
    )
    assert len(results) == 13
    assert all(value > 0 for value in results.values())
    assert results["md_entry_cached_us"] < results["md_entry_uncached_us"]
    assert results["blocks_entry_cached_us"] < results["blocks_entry_uncached_us"]
    assert results["index_cached_us"] < results["index_uncached_us"]
    table = benchmark["report"](results, results)
    assert table.count("+0.0%") == len(results)
