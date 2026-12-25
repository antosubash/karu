"""Tests for client-side component hydration (window.KaruPages) and the built-in Map component."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import pytest
from karu import Options, Registrar
from pages_app import Browser, app_options, create_user, extract_meta_csrf, sign_in

from karu_pages import (
    BlockContext,
    BlockValidationError,
    Component,
    PagesPackage,
    Prop,
    VendorAsset,
    anyone,
    builtin_components,
    client_mount,
    extend,
    validate_blocks,
)
from karu_pages.components import build_registry


def test_map_block_validation_enforces_geo_and_url_bounds() -> None:
    registry = build_registry((), defaults=builtin_components())

    valid = validate_blocks(
        [
            {
                "type": "map",
                "props": {
                    "heading": "Visit Vienna",
                    "latitude": 48.2082,
                    "longitude": 16.3738,
                    "zoom": 14,
                    "style": "topo",
                    "height": 450,
                    "markers": [
                        {
                            "title": "HQ",
                            "description": "Stephansplatz 1",
                            "lat": 48.2082,
                            "lng": 16.3738,
                        }
                    ],
                },
            }
        ],
        registry,
    )
    assert valid[0]["props"]["zoom"] == 14
    assert valid[0]["props"]["style"] == "topo"
    assert valid[0]["props"]["markers"][0]["title"] == "HQ"

    with pytest.raises(BlockValidationError, match="at most 85"):
        validate_blocks([{"type": "map", "props": {"latitude": 95}}], registry)

    with pytest.raises(BlockValidationError, match="at most 180"):
        validate_blocks([{"type": "map", "props": {"longitude": 210}}], registry)

    with pytest.raises(BlockValidationError, match="at most 18"):
        validate_blocks([{"type": "map", "props": {"zoom": 22}}], registry)

    with pytest.raises(BlockValidationError, match="URL"):
        validate_blocks(
            [{"type": "map", "props": {"tile_url": "javascript:alert(1)"}}],
            registry,
        )


async def test_map_loads_client_runtime_on_demand_while_static_pages_stay_zero_js() -> None:
    pkg = PagesPackage(can_edit=anyone)
    async with Browser(app_options(pkg)) as client, client.refresh_database():
        await create_user(client, email="ada@example.com")
        await sign_in(client, email="ada@example.com")

        # 1. Static page with no client-side blocks ships 0 KB of JavaScript.
        (
            await client.command().run(
                "pages:create", "static-only", "--preset", "about", "--publish"
            )
        ).assert_success()
        static_resp = await client.get("/pages/static-only")
        static_resp.assert_ok()
        assert "<script" not in static_resp.text
        assert "map.css" not in static_resp.text

        # 2. Nested Map block inside a Section loads runtime.js + map.js + map.css.
        form = await client.get("/builder/new")
        token = _extract_hidden_token(form.text)
        created = await client.post(
            "/builder/new",
            data={"_token": token, "title": "Contact", "slug": "contact", "preset": "blank"},
        )
        edit_url = created.headers["location"]
        page_id = edit_url.rstrip("/").split("/")[-2]

        studio = await client.get(edit_url)
        studio.assert_ok()
        # Editor always loads runtime.js + map.js + map.css so dragging Map works immediately.
        studio.assert_see("runtime.js").assert_see("map.js").assert_see("map.css")
        csrf = extract_meta_csrf(studio.text)

        blocks = [
            {
                "id": "sec_1",
                "type": "section",
                "props": {"theme": "muted", "padding": "md", "width": "normal"},
                "slots": {
                    "children": [
                        {
                            "id": "map_1",
                            "type": "map",
                            "props": {
                                "heading": "Find our office",
                                "latitude": 48.2082,
                                "longitude": 16.3738,
                                "zoom": 13,
                                "style": "osm",
                                "markers": [
                                    {
                                        "title": "</script><script>alert(1)</script>",
                                        "description": "Main office",
                                        "lat": 48.2082,
                                        "lng": 16.3738,
                                    }
                                ],
                            },
                            "slots": {},
                        }
                    ]
                },
            }
        ]

        (
            await client.put(
                f"/builder/{page_id}",
                json={"blocks": blocks},
                headers={"X-CSRF-Token": csrf, "Accept": "application/json"},
            )
        ).assert_ok()
        (
            await client.post(
                f"/builder/{page_id}/publish",
                json={},
                headers={"X-CSRF-Token": csrf, "Accept": "application/json"},
            )
        ).assert_ok()

        pub = await client.get("/pages/contact")
        pub.assert_ok()
        pub.assert_see("Find our office")
        pub.assert_see('data-kp-client="map"')
        pub.assert_see("runtime.js")
        pub.assert_see("map.js")
        pub.assert_see("map.css")
        # XSS inside marker title is safely escaped inside application/json script block.
        assert "</script><script>alert(1)</script>" not in pub.text
        marker = '<script type="application/json" class="kp-client-props">'
        start = pub.text.index(marker) + len(marker)
        end = pub.text.index("</script>", start)
        payload = json.loads(pub.text[start:end])
        assert payload["markers"][0]["title"] == "</script><script>alert(1)</script>"

        # Vendor assets themselves are served cleanly with 200 OK.
        (await client.get("/vendor/pages/runtime.js")).assert_ok().assert_see("window.KaruPages")
        (await client.get("/vendor/pages/map.js")).assert_ok().assert_see('register("map"')
        (await client.get("/vendor/pages/map.css")).assert_ok().assert_see(".kp-map-viewport")


async def test_third_party_package_can_ship_client_rendered_component(tmp_path: Path) -> None:
    """Another package can register a client-rendered component with its own JS & CSS assets."""
    assets_dir = tmp_path / "chart_assets"
    assets_dir.mkdir()
    (assets_dir / "chart.js").write_text(
        'window.KaruPages.register("sparkline", () => {});', encoding="utf-8"
    )
    (assets_dir / "chart.css").write_text(".sparkline { min-height: 120px; }", encoding="utf-8")

    def render_chart(ctx: BlockContext) -> str:
        return client_mount(
            "sparkline",
            ctx.props,
            block_id=ctx.block_id,
            class_name="sparkline",
            fallback="Loading chart…",
        )

    @dataclass(frozen=True, slots=True)
    class ChartsPackage:
        def register(self, r: Registrar) -> None:
            r.vendor_assets("charts", assets_dir)
            extend(r).component(
                Component(
                    type="sparkline",
                    label="Sparkline",
                    category="Analytics",
                    props=(Prop("metric", "Metric", default="revenue"),),
                    scripts=(VendorAsset("charts", "chart.js"),),
                    stylesheets=(VendorAsset("charts", "chart.css"),),
                    render=render_chart,
                )
            )

    base = app_options(PagesPackage(can_edit=anyone))
    opts = Options(
        env=base.env,
        packages=(ChartsPackage(), PagesPackage(can_edit=anyone)),
        users=base.users,
        migrations=base.migrations,
    )

    async with Browser(opts) as client, client.refresh_database():
        await create_user(client, email="ada@example.com")
        await sign_in(client, email="ada@example.com")

        # Page WITHOUT sparkline does not load charts/chart.js.
        (
            await client.command().run("pages:create", "plain", "--preset", "about", "--publish")
        ).assert_success()
        plain = await client.get("/pages/plain")
        plain.assert_ok()
        assert "charts/chart.js" not in plain.text

        # Page WITH sparkline loads runtime.js + charts/chart.js + charts/chart.css.
        form = await client.get("/builder/new")
        token = _extract_hidden_token(form.text)
        created = await client.post(
            "/builder/new",
            data={"_token": token, "title": "Metrics", "slug": "metrics", "preset": "blank"},
        )
        edit_url = created.headers["location"]
        page_id = edit_url.rstrip("/").split("/")[-2]

        studio = await client.get(edit_url)
        studio.assert_ok().assert_see("charts/chart.js").assert_see("charts/chart.css")
        csrf = extract_meta_csrf(studio.text)

        (
            await client.put(
                f"/builder/{page_id}",
                json={"blocks": [{"type": "sparkline", "props": {"metric": "signups"}}]},
                headers={"X-CSRF-Token": csrf, "Accept": "application/json"},
            )
        ).assert_ok()
        (
            await client.post(
                f"/builder/{page_id}/publish",
                json={},
                headers={"X-CSRF-Token": csrf, "Accept": "application/json"},
            )
        ).assert_ok()

        live = await client.get("/pages/metrics")
        live.assert_ok()
        live.assert_see("runtime.js").assert_see("charts/chart.js").assert_see("charts/chart.css")
        live.assert_see('data-kp-client="sparkline"')


def _extract_hidden_token(html: str) -> str:
    marker = 'name="_token" value="'
    start = html.index(marker) + len(marker)
    return html[start : html.index('"', start)]
