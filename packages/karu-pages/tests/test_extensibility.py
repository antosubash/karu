"""Cross-package extensibility tests via karu_pages.extend(r) / karu.builder(r, PageBuilder)."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from karu import Options, Registrar, StartupError, db, require_app, services_of
from karu.config import read_testing_env
from karu.testing import TestClient
from markupsafe import Markup
from pages_app import (
    Browser,
    User,
    app_options,
    create_user,
    extract_meta_csrf,
    sign_in,
)

from karu_pages import (
    BlockContext,
    Component,
    PageBuilder,
    PagesPackage,
    Preset,
    Prop,
    SitemapEntry,
    anyone,
    extend,
)


def _billing_pricing_component() -> Component:
    async def render_pricing(ctx: BlockContext) -> Markup:
        # Dynamic async renderer reading live data from the app's database.
        async with db.session(read_only=True) as session:
            user_count = len((await session.scalars(sa.select(User))).all())
        return Markup(
            '<section class="billing-pricing"><h2>{}</h2><p>Trusted by {} users</p></section>'
        ).format(ctx.props["heading"], user_count)

    return Component(
        type="billing-pricing",
        label="Pricing table",
        category="Billing",
        icon="pricing-coin",
        description="Dynamic pricing table contributed by karu-billing.",
        props=(Prop("heading", "Heading", default="Transparent pricing"),),
        render=render_pricing,
    )


def _blog_feed_component() -> Component:
    return Component(
        type="blog-feed",
        label="Latest posts",
        category="Blog",
        icon="box",
        props=(
            Prop("limit", "Posts to show", kind="number", default=3, min_value=1, max_value=12),
        ),
        render=lambda ctx: Markup('<div class="blog-feed">Showing {} posts</div>').format(
            ctx.props["limit"]
        ),
    )


@dataclass(frozen=True, slots=True)
class BillingExtensionPackage:
    """Example third-party package registering components, CSS, icons, and a preset."""

    assets_dir: Path

    def register(self, r: Registrar) -> None:
        r.vendor_assets("billing", self.assets_dir)
        pages = extend(r)
        pages.component(_billing_pricing_component())
        pages.stylesheet("billing", "pricing.css")
        pages.icon("pricing-coin", "M12 2v20M17 5H9.5a3.5 3.5 0 0 0 0 7h5")
        pages.preset(
            Preset(
                name="pricing",
                label="Pricing page",
                description="Pre-built pricing page from BillingPackage.",
                blocks=lambda: [
                    {"type": "billing-pricing", "props": {"heading": "Choose your plan"}}
                ],
            )
        )


@dataclass(frozen=True, slots=True)
class BlogExtensionPackage:
    """Second third-party package listed after PagesPackage."""

    def register(self, r: Registrar) -> None:
        extend(r).component(_blog_feed_component())


async def test_packages_before_and_after_pages_package_extend_studio_and_public(
    tmp_path: Path,
) -> None:
    """Packages registered before OR after PagesPackage add components, CSS, icons, and presets."""
    assets_dir = tmp_path / "billing_assets"
    assets_dir.mkdir()
    (assets_dir / "pricing.css").write_text(".billing-pricing { padding: 2rem; }", encoding="utf-8")

    base = app_options(PagesPackage(can_edit=anyone))
    opts = Options(
        env=base.env,
        packages=(
            BillingExtensionPackage(assets_dir=assets_dir),  # BEFORE PagesPackage
            PagesPackage(can_edit=anyone),
            BlogExtensionPackage(),  # AFTER PagesPackage
        ),
        users=base.users,
        migrations=base.migrations,
    )

    async with Browser(opts) as client, client.refresh_database():
        await create_user(client, email="ada@example.com")
        await sign_in(client, email="ada@example.com")

        # 1. Custom preset from BillingExtensionPackage appears on /builder/new.
        create_form = await client.get("/builder/new")
        create_form.assert_ok().assert_see("Pricing page").assert_see(
            "Pre-built pricing page from BillingPackage."
        )

        # 2. Creating a page using that package preset populates its custom component.
        token = _extract_hidden_token(create_form.text)
        created = await client.post(
            "/builder/new",
            data={"_token": token, "title": "Plans", "slug": "plans", "preset": "pricing"},
        )
        created.assert_status(303)
        edit_url = created.headers["location"]
        page_id = edit_url.rstrip("/").split("/")[-2]

        # 3. Visual studio includes both packages' components, custom icon, and vendor stylesheet!
        studio = await client.get(edit_url)
        studio.assert_ok()
        studio.assert_see("billing/pricing.css")
        studio.assert_see("Choose your plan")
        studio.assert_see("Trusted by 1 users")  # async DB query inside custom renderer!

        bootstrap = _parse_bootstrap(studio.text)
        comp_types = {c["type"] for c in bootstrap["components"]}
        assert "billing-pricing" in comp_types
        assert "blog-feed" in comp_types
        assert "pricing-coin" in bootstrap["icons"]

        # 4. Publish and verify live public page loads billing/pricing.css and async rendered data!
        csrf = extract_meta_csrf(studio.text)
        (
            await client.post(
                f"/builder/{page_id}/publish",
                json={},
                headers={"X-CSRF-Token": csrf, "Accept": "application/json"},
            )
        ).assert_ok()

        public = await client.get("/pages/plans")
        public.assert_ok()
        public.assert_see("billing/pricing.css")
        public.assert_see("Choose your plan")
        public.assert_see("Trusted by 1 users")

        # 5. CLI pages:create also accepts package-contributed presets!
        (
            await client.command().run(
                "pages:create", "cli-plans", "--preset", "pricing", "--publish"
            )
        ).assert_success()
        (await client.get("/pages/cli-plans")).assert_ok().assert_see("Choose your plan")


async def test_app_register_hook_can_override_and_remove_components() -> None:
    """App's Options(register=...) runs last and can override or remove any component."""

    def custom_hero_render(ctx: BlockContext) -> Markup:
        return Markup('<header class="app-custom-hero">{}</header>').format(ctx.props["heading"])

    custom_hero = Component(
        type="hero",
        label="Custom Hero",
        props=(Prop("heading", "Heading", default="App Hero"),),
        render=custom_hero_render,
    )

    def app_register(r: Registrar) -> None:
        pages = extend(r)
        pages.component(custom_hero, replace=True)
        pages.remove("faq", "stats")

    base = app_options(PagesPackage(can_edit=anyone))
    opts = Options(
        env=base.env,
        packages=base.packages,
        register=app_register,
        users=base.users,
        migrations=base.migrations,
    )

    async with Browser(opts) as client, client.refresh_database(), client.app.scope():
        registry = services_of(PageBuilder).registry
        assert registry.has("hero")
        assert registry.get("hero") == custom_hero
        assert not registry.has("faq")
        assert not registry.has("stats")


async def test_include_defaults_false_succeeds_when_another_package_adds_components() -> None:
    """PagesPackage(include_defaults=False) works when a companion package provides components."""
    base = app_options(PagesPackage(can_edit=anyone, include_defaults=False))
    opts = Options(
        env=base.env,
        packages=(
            PagesPackage(can_edit=anyone, include_defaults=False),
            BlogExtensionPackage(),
        ),
        users=base.users,
        migrations=base.migrations,
    )
    async with Browser(opts) as client, client.app.scope():
        registry = services_of(PageBuilder).registry
        assert [c.type for c in registry.all()] == ["blog-feed"]


async def test_conflicting_packages_without_replace_fail_at_startup() -> None:
    @dataclass(frozen=True, slots=True)
    class PkgA:
        def register(self, r: Registrar) -> None:
            extend(r).component(_blog_feed_component())

    @dataclass(frozen=True, slots=True)
    class PkgB:
        def register(self, r: Registrar) -> None:
            extend(r).component(_blog_feed_component())

    base = app_options(PagesPackage(can_edit=anyone))
    opts = Options(
        env=base.env,
        packages=(PkgA(), PagesPackage(can_edit=anyone), PkgB()),
        users=base.users,
        migrations=base.migrations,
    )
    with pytest.raises(StartupError) as exc_info:
        async with Browser(opts):
            pass
    assert any(
        "Duplicate page builder component type" in str(err) for err in exc_info.value.exceptions
    )


async def test_calling_extend_without_pages_package_is_safe_noop() -> None:
    """A package can call extend(r).component(...) even in apps that do not install PagesPackage."""
    opts = Options(env=read_testing_env(), packages=(BlogExtensionPackage(),))
    async with TestClient(opts) as client:
        (await client.get("/builder")).assert_not_found()


async def test_page_builder_is_immutable_after_startup() -> None:
    async with Browser(app_options(PagesPackage(can_edit=anyone))) as client, client.app.scope():
        pb = services_of(PageBuilder)
        with pytest.raises(RuntimeError, match="after startup"):
            pb.component(_blog_feed_component())


def test_invalid_custom_svg_icon_is_rejected() -> None:
    pb = PageBuilder()
    with pytest.raises(ValueError, match="SVG path"):
        pb.icon("bad", 'M0 0"><script>alert(1)</script>')


def _extract_hidden_token(html: str) -> str:
    marker = 'name="_token" value="'
    start = html.index(marker) + len(marker)
    return html[start : html.index('"', start)]


def _parse_bootstrap(html: str) -> dict[str, Any]:
    marker = '<script type="application/json" id="kp-bootstrap">'
    start = html.index(marker) + len(marker)
    end = html.index("</script>", start)
    return json.loads(html[start:end])


class ShopPackage:
    def register(self, r: Registrar) -> None:
        async def addresses() -> list[SitemapEntry]:
            path = require_app("test").urls.route_path("pages.public.show", "from-the-shop")
            moment = datetime(2026, 5, 4, 12, tzinfo=timezone(timedelta(hours=2)))
            naive = datetime(2026, 5, 4, 12)  # read as UTC
            return [SitemapEntry(path, moment), SitemapEntry("/a?b=1&c=2", naive)]

        extend(r).sitemap(addresses)


async def test_another_package_adds_addresses_to_the_sitemap() -> None:
    base = app_options(PagesPackage(can_edit=anyone), APP_URL="https://example.com")
    options = replace(base, packages=(ShopPackage(), *base.packages))
    async with Browser(options) as client, client.refresh_database():
        for _ in range(2):  # the pages' part is cached, the rest is asked for again
            sitemap = await client.get("/pages/sitemap.xml")

            assert (
                "<url><loc>https://example.com/pages/from-the-shop</loc>"
                "<lastmod>2026-05-04T10:00:00Z</lastmod></url>"
            ) in sitemap.text
            assert (
                "<loc>https://example.com/a?b=1&amp;c=2</loc><lastmod>2026-05-04T12:00:00Z</lastmod>"
            ) in sitemap.text


def test_what_the_sitemap_cannot_list_is_refused() -> None:
    with pytest.raises(ValueError, match="start with '/'"):
        SitemapEntry("products/1")
    with pytest.raises(TypeError, match="async function"):
        PageBuilder().sitemap([SitemapEntry("/a")])  # ty: ignore[invalid-argument-type]
