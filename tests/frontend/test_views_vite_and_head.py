"""Tests for Phase 4 Slice 4-1: karu.view, karu.vite, karu.head, and karu.head.jsonld."""

from __future__ import annotations

import hashlib
import json
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from markupsafe import Markup
from rich.console import Console as RichConsole

from karu._internal.errors import ScopeError
from karu._internal.scope import enter_unit
from karu.console import parse_params
from karu.console.command import ConsoleContext
from karu.head import (
    Feed,
    Head,
    HeadConfig,
    Icon,
    Image,
    Link,
    Preload,
    ThemeColor,
    apple_touch_icon,
    atom,
    canonical_url,
    error_page,
    guard_head,
    guard_text,
    guard_url,
    jsonld,
    rss,
)
from karu.pagination import Paginator, SimplePaginator
from karu.view import (
    VendorAssets,
    VendorPublishCommand,
    ViewEngine,
    ViewNotFoundError,
    share,
    vendor_asset,
    view,
)
from karu.vite import Vite
from karu.web import Response


def _write(path: Path, content: str | bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    return path


class TestViewEngine:
    def test_dot_lookup_extensions_and_autoescape(self, tmp_path: Path) -> None:
        _write(tmp_path / "home.html", "<h1>{{ title }}</h1>")
        _write(tmp_path / "emails" / "welcome.jinja", "<p>{{ user }}</p>")
        _write(tmp_path / "reports" / "daily.jinja2", "<span>{{ count }}</span>")

        engine = ViewEngine(tmp_path, app_env="production")
        assert engine.env.is_async is False
        assert engine.env.auto_reload is False
        assert engine.exists("home")
        assert engine.exists("emails.welcome")
        assert engine.exists("emails/welcome.jinja")
        assert engine.exists("reports.daily")
        assert not engine.exists("missing.page")

        assert engine.render("home", {"title": "<script>xss</script>"}) == (
            "<h1>&lt;script&gt;xss&lt;/script&gt;</h1>"
        )
        assert engine.render("emails.welcome", {"user": "<b>Alice</b>"}) == (
            "<p>&lt;b&gt;Alice&lt;/b&gt;</p>"
        )
        assert engine.render("reports.daily", {"count": "<img onerror=1>"}) == (
            "<span>&lt;img onerror=1&gt;</span>"
        )

        resp = engine.view("home", {"title": "Hello"}, status=201)
        assert resp.status == 201
        assert resp.media_type == "text/html; charset=utf-8"
        assert resp.body == b"<h1>Hello</h1>"

    def test_auto_reload_gating(self, tmp_path: Path) -> None:
        assert ViewEngine(tmp_path, app_env="local").env.auto_reload is True
        assert ViewEngine(tmp_path, app_env="production", debug=True).env.auto_reload is True
        assert ViewEngine(tmp_path, app_env="production", debug=False).env.auto_reload is False
        assert ViewEngine(tmp_path, app_env="staging", debug=False).env.auto_reload is False

    def test_resolved_path_cache_behavior(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from karu.view import engine as view_engine_mod

        views_dir = tmp_path / "views"
        pkg_a = tmp_path / "pkg_a"
        pkg_b = tmp_path / "pkg_b"
        _write(views_dir / "page.html", "<p>{{ name }}</p>")
        _write(views_dir / "note.txt", "raw {{ name }}")
        _write(pkg_a / "card.html", "<div>a</div>")
        _write(pkg_b / "card.html", "<div>b</div>")

        calls = 0
        real_resolve = view_engine_mod.resolve_static_file

        def counting_resolve(root: Path, rel: str, *, block_dotfiles: bool = True) -> Path | None:
            nonlocal calls
            calls += 1
            return real_resolve(root, rel, block_dotfiles=block_dotfiles)

        monkeypatch.setattr(view_engine_mod, "resolve_static_file", counting_resolve)

        prod = ViewEngine(views_dir, app_env="production")
        assert prod.view("page", {"name": "<b>1</b>"}).body == b"<p>&lt;b&gt;1&lt;/b&gt;</p>"
        first_calls = calls
        assert first_calls > 0
        for _ in range(5):
            assert prod.view("page", {"name": "2"}).body == b"<p>2</p>"
        # Subsequent renders hit the resolved-path cache instead of scanning disk.
        assert calls == first_calls

        # Plain-text rejection and text autoescape=False still work on cached paths.
        assert prod.render("note", {"name": "<b>ok</b>"}) == "raw <b>ok</b>"
        with pytest.raises(ViewNotFoundError):
            prod.view("note", {"name": "x"})

        # Missing templates are not cached, so newly created files are found.
        assert not prod.exists("late")
        _write(views_dir / "late.html", "<p>late</p>")
        assert prod.exists("late")

        # Non-string / unhashable names return False rather than raising TypeError.
        assert not prod.exists([])  # ty: ignore[invalid-argument-type]

        # Re-registering a namespace clears both the resolved-path cache and Jinja2's cache.
        prod.register_namespace("ui", pkg_a)
        assert prod.render("ui::card") == "<div>a</div>"
        prod.register_namespace("ui", pkg_b)
        assert prod.render("ui::card") == "<div>b</div>"

        # Enabling env.auto_reload after __init__ (e.g. configure_views) bypasses cached paths.
        prod.env.auto_reload = True
        _write(views_dir / "vendor" / "ui" / "card.html", "<div>live-override</div>")
        assert prod.render("ui::card") == "<div>live-override</div>"

        # When auto_reload=True, resolved paths are never cached so overrides take effect.
        local = ViewEngine(views_dir, app_env="local")
        local.register_namespace("ui", pkg_a)
        assert local.render("ui::card") == "<div>live-override</div>"
        _write(views_dir / "vendor" / "ui" / "card.html", "<div>override</div>")
        assert local.render("ui::card") == "<div>override</div>"

    def test_namespace_and_app_override_precedence(self, tmp_path: Path) -> None:
        views_dir = tmp_path / "views"
        pkg_dir = tmp_path / "pkg_views"
        _write(pkg_dir / "widget" / "card.html", "<div class='pkg'>{{ label }}</div>")
        _write(pkg_dir / "widget" / "footer.html", "<footer>pkg footer</footer>")

        engine = ViewEngine(views_dir, app_env="local")
        engine.register_namespace("acme-ui", pkg_dir)
        assert engine.namespaces() == {"acme-ui": pkg_dir}
        assert engine.render("acme-ui::widget.card", {"label": "A"}) == "<div class='pkg'>A</div>"

        # App override wins over package template
        _write(
            views_dir / "vendor" / "acme-ui" / "widget" / "card.html",
            "<div class='app'>{{ label }}</div>",
        )
        assert engine.render("acme-ui::widget.card", {"label": "B"}) == "<div class='app'>B</div>"
        assert engine.render("acme-ui::widget.footer") == "<footer>pkg footer</footer>"

        with pytest.raises(ValueError):
            engine.register_namespace("bad/ns", pkg_dir)
        with pytest.raises(ValueError):
            engine.register_namespace("bad..ns", pkg_dir)

    def test_register_function_and_global_shared(self, tmp_path: Path) -> None:
        _write(tmp_path / "fn.html", "{{ upper(name) }}:{{ site }}")
        engine = ViewEngine(tmp_path)
        engine.register_function("upper", lambda s: s.upper())
        engine.share("site", "Karu")
        assert engine.render("fn", {"name": "home"}) == "HOME:Karu"

    async def test_request_scoped_share_isolation_and_helpers(self, tmp_path: Path) -> None:
        views_dir = tmp_path / "views"
        assets_dir = tmp_path / "pkg_assets"
        _write(views_dir / "page.html", "{{ who }}|{{ site }}|{{ asset }}")
        _write(assets_dir / "app.css", "body{}")

        engine = ViewEngine(views_dir)
        engine.share("site", "GlobalSite")
        assets = VendorAssets()
        assets.register("ui", assets_dir)
        app = SimpleNamespace(views=engine, vendor_assets=assets)

        with pytest.raises(ScopeError):
            engine.share_request("who", "outside")

        async with enter_unit(app):
            engine.share_request("who", "Alice")
            url = vendor_asset("ui", "app.css")
            resp = view("page", {"asset": url})
            assert resp.body.decode("utf-8").startswith("Alice|GlobalSite|/vendor/ui/app.css?v=")

        async with enter_unit(app):
            # Must NOT leak "Alice" from previous UnitScope
            share("who", "Bob")
            assert engine.render("page", {"asset": "none"}) == "Bob|GlobalSite|none"
            # Explicit data overrides request-shared
            assert engine.render("page", {"who": "Carol", "asset": "x"}) == "Carol|GlobalSite|x"

        # Outside UnitScope, only app-level shared context applies
        assert engine.render("page", {"who": "Anon", "asset": "y"}) == "Anon|GlobalSite|y"

    def test_path_traversal_and_symlink_escape_rejected(self, tmp_path: Path) -> None:
        views_dir = tmp_path / "views"
        pkg_dir = tmp_path / "pkg"
        outside = tmp_path / "secret.html"
        _write(outside, "TOP_SECRET")
        views_dir.mkdir()
        pkg_dir.mkdir()

        escape_link = views_dir / "escape.html"
        escape_link.symlink_to(outside)
        pkg_escape = pkg_dir / "leak.html"
        pkg_escape.symlink_to(outside)

        engine = ViewEngine(views_dir)
        engine.register_namespace("pkg", pkg_dir)

        for bad in (
            "../secret.html",
            "../secret",
            "a/../secret",
            "/etc/passwd",
            "a\\b",
            "home\x00.html",
            "escape",
            "escape.html",
            "pkg::../secret",
            "pkg::leak",
            "pkg::a::b",
            "pkg::",
            "::home",
            "",
        ):
            assert not engine.exists(bad), f"expected {bad!r} to be rejected"
            with pytest.raises(ViewNotFoundError):
                engine.render(bad)


class TestVendorAssetsAndPublish:
    def test_asset_url_hash_cache_and_escape_protection(self, tmp_path: Path) -> None:
        pkg_dir = tmp_path / "assets"
        outside = tmp_path / "secret.txt"
        _write(outside, "secret")
        css = _write(pkg_dir / "styles.css", b"body { color: red; }")
        (pkg_dir / "escape.css").symlink_to(outside)

        assets = VendorAssets()
        assets.register("ui", pkg_dir)

        digest = hashlib.sha256(b"body { color: red; }").hexdigest()[:12]
        assert assets.asset_url("ui", "styles.css") == f"/vendor/ui/styles.css?v={digest}"

        # Updating file updates digest (new mtime/size)
        new_bytes = b"body { color: blue; background: #fff; }"
        _write(css, new_bytes)
        new_digest = hashlib.sha256(new_bytes).hexdigest()[:12]
        assert assets.asset_url("ui", "styles.css") == f"/vendor/ui/styles.css?v={new_digest}"

        assert assets.resolve_file("ui", "../secret.txt") is None
        assert assets.resolve_file("ui", "escape.css") is None
        assert assets.resolve_file("ui", "/etc/passwd") is None
        assert assets.resolve_file("ui", "styles.css\x00.png") is None
        assert assets.resolve_file("ui", "a\\b.css") is None
        assert assets.serve_response("ui", "escape.css").status == 404
        assert assets.serve_response("ui", "../secret.txt").status == 404

    def test_serve_response_headers_and_sandbox_csp(self, tmp_path: Path) -> None:
        pkg_dir = tmp_path / "assets"
        _write(pkg_dir / "app.css", "body{}")
        _write(pkg_dir / "app.js", "console.log(1)")
        _write(pkg_dir / "icon.png", b"\x89PNG\r\n\x1a\n")
        _write(pkg_dir / "font.woff2", b"wOF2")
        _write(pkg_dir / "logo.svg", "<svg xmlns='http://www.w3.org/2000/svg'></svg>")
        _write(pkg_dir / "evil.html", "<script>alert(1)</script>")
        _write(pkg_dir / "feed.xml", "<rss/>")
        _write(pkg_dir / "blob.bin", b"\x00\x01")

        assets = VendorAssets()
        assets.register("ui", pkg_dir)

        for safe in ("app.css", "app.js", "icon.png", "font.woff2"):
            version = assets.asset_url("ui", safe).rpartition("?v=")[2]
            resp = assets.serve_response("ui", safe, version=version)
            assert resp.status == 200
            assert resp.headers["Cache-Control"] == "public, max-age=31536000, immutable"
            assert resp.headers["X-Content-Type-Options"] == "nosniff"
            assert "Content-Security-Policy" not in resp.headers

        for sandboxed in ("logo.svg", "evil.html", "feed.xml", "blob.bin"):
            resp = assets.serve_response("ui", sandboxed)
            assert resp.status == 200
            assert resp.headers["X-Content-Type-Options"] == "nosniff"
            assert resp.headers["Content-Security-Policy"] == "sandbox; default-src 'none'"

    async def test_vendor_publish_command(self, tmp_path: Path) -> None:
        app_root = tmp_path / "app"
        pkg_a_views = tmp_path / "pkg_a_views"
        pkg_b_views = tmp_path / "pkg_b_views"
        pkg_a_assets = tmp_path / "pkg_a_assets"
        outside = tmp_path / "outside.txt"
        _write(outside, "nope")
        _write(pkg_a_views / "card.html", "<div>v1</div>")
        _write(pkg_b_views / "btn.html", "<button>ok</button>")
        _write(pkg_a_assets / "a.css", "a{}")
        (pkg_a_assets / "link.css").symlink_to(outside)

        engine = ViewEngine(app_root / "resources" / "views")
        engine.register_namespace("alpha", pkg_a_views)
        engine.register_namespace("beta", pkg_b_views)
        assets = VendorAssets(app_root / "public")
        assets.register("alpha", pkg_a_assets)
        app = SimpleNamespace(
            env=SimpleNamespace(root=app_root), views=engine, vendor_assets=assets
        )

        cmd = VendorPublishCommand()
        buf = StringIO()
        ctx = ConsoleContext(
            app=app,
            console=RichConsole(file=buf, force_terminal=False),
            params=parse_params(cmd, ("--namespace=alpha",)),
        )
        assert await cmd.handle(ctx) == 0

        published_view = app_root / "resources" / "views" / "vendor" / "alpha" / "card.html"
        assert published_view.read_text(encoding="utf-8") == "<div>v1</div>"
        assert (app_root / "public" / "vendor" / "alpha" / "a.css").is_file()
        assert not (app_root / "public" / "vendor" / "alpha" / "link.css").exists()
        assert not (app_root / "resources" / "views" / "vendor" / "beta").exists()

        # Skip existing without --force
        _write(published_view, "<div>custom</div>")
        assert await cmd.handle(ctx) == 0
        assert published_view.read_text(encoding="utf-8") == "<div>custom</div>"

        # Overwrite with --force
        ctx_force = ConsoleContext(
            app=app,
            console=RichConsole(file=StringIO(), force_terminal=False),
            params=parse_params(cmd, ("--namespace=alpha",)),
            force=True,
        )
        assert await cmd.handle(ctx_force) == 0
        assert published_view.read_text(encoding="utf-8") == "<div>v1</div>"

    def test_only_current_urls_are_cached_for_good(self, tmp_path: Path) -> None:
        _write(tmp_path / "pkg" / "app.js", "one")
        assets = VendorAssets()
        assets.register("ui", tmp_path / "pkg")
        old = assets.asset_url("ui", "app.js").rpartition("?v=")[2]
        assert "immutable" in _cache_control(assets.serve_response("ui", "app.js", version=old))

        _write(tmp_path / "pkg" / "app.js", "changed")
        for version in (old, ""):
            resp = assets.serve_response("ui", "app.js", version=version)
            assert _cache_control(resp) == "no-cache"

    def test_published_files_replace_the_packages(self, tmp_path: Path) -> None:
        _write(tmp_path / "pkg" / "app.js", "package")
        _write(tmp_path / "pkg" / "other.js", "other")
        published = _write(tmp_path / "public" / "vendor" / "ui" / "app.js", "ours")
        assets = VendorAssets(tmp_path / "public")
        assets.register("ui", tmp_path / "pkg")
        assert assets.resolve_file("ui", "app.js") == published
        assert assets.resolve_file("ui", "other.js") == tmp_path / "pkg" / "other.js"
        assert assets.resolve_file("unknown", "app.js") is None


def _cache_control(resp: Response) -> str:
    return resp.headers["cache-control"]


class TestVite:
    def test_hot_file_strictly_local_only(self, tmp_path: Path) -> None:
        _write(tmp_path / "hot", "http://localhost:5173\n")
        manifest_data = {
            "src/main.ts": {"file": "assets/main-abc.js", "isEntry": True},
        }
        _write(tmp_path / "build" / "manifest.json", json.dumps(manifest_data))

        for env in ("production", "staging", "testing", "dev"):
            vite = Vite(tmp_path, app_env=env)
            assert vite.is_hmr() is False
            assert vite.react_refresh() == Markup("")
            assert vite.version() != "hmr"
            rendered = str(vite.tags("src/main.ts"))
            assert "localhost:5173" not in rendered
            assert 'src="/build/assets/main-abc.js"' in rendered

        local_vite = Vite(tmp_path, app_env="local", nonce_fn=lambda: 'abc"123')
        assert local_vite.is_hmr() is True
        assert local_vite.version() == "hmr"
        hmr_tags = str(local_vite.tags("src/main.ts"))
        # A bare-origin hot file means "the dev server's base", i.e. /build/ (round-5 fix).
        assert '<script type="module" src="http://localhost:5173/build/@vite/client"' in hmr_tags
        assert '<script type="module" src="http://localhost:5173/build/src/main.ts"' in hmr_tags
        assert 'nonce="abc&#34;123"' in hmr_tags
        refresh = str(local_vite.react_refresh())
        assert "http://localhost:5173/build/@react-refresh" in refresh
        assert 'nonce="abc&#34;123"' in refresh

    @pytest.mark.parametrize(
        "bad_url",
        [
            "javascript:alert(1)",
            "vbscript:msgbox(1)",
            "data:text/html,<script>alert(1)</script>",
            "http://localhost:5173\r\nX-Injected: 1",
            "http://localhost:5173/<script>",
            'http://localhost:5173 "bad"',
            "ftp://localhost:5173",
            "",
        ],
    )
    def test_invalid_hot_url_rejected(self, tmp_path: Path, bad_url: str) -> None:
        _write(tmp_path / "hot", bad_url)
        vite = Vite(tmp_path, app_env="local")
        with pytest.raises(ValueError):
            vite.tags("src/main.ts")

    def test_production_manifest_transitive_imports_css_and_version(self, tmp_path: Path) -> None:
        manifest = {
            "src/app.ts": {
                "file": "assets/app-1.js",
                "isEntry": True,
                "imports": ["_shared.js"],
                "css": ["assets/app-1.css"],
            },
            "_shared.js": {
                "file": "assets/shared-2.js",
                "imports": ["_deep.js"],
                "css": ["assets/shared-2.css"],
            },
            "_deep.js": {
                "file": "assets/deep-3.js",
                "imports": ["_shared.js"],  # cyclic import guard
            },
            "src/theme.css": {
                "file": "assets/theme-4.css",
                "isEntry": True,
            },
        }
        raw = json.dumps(manifest).encode("utf-8")
        _write(tmp_path / "build" / "manifest.json", raw)

        vite = Vite(tmp_path, app_env="production", nonce_fn=lambda: "n0nce")
        expected_version = hashlib.sha256(raw).hexdigest()[:12]
        assert vite.version() == expected_version

        html_out = str(vite.tags("src/app.ts", "src/theme.css"))
        assert '<link rel="stylesheet" href="/build/assets/shared-2.css" nonce="n0nce">' in html_out
        assert '<link rel="stylesheet" href="/build/assets/app-1.css" nonce="n0nce">' in html_out
        assert '<link rel="stylesheet" href="/build/assets/theme-4.css" nonce="n0nce">' in html_out
        assert '<link rel="modulepreload" href="/build/assets/deep-3.js" nonce="n0nce">' in html_out
        assert (
            '<link rel="modulepreload" href="/build/assets/shared-2.js" nonce="n0nce">' in html_out
        )
        assert '<script type="module" src="/build/assets/app-1.js" nonce="n0nce"></script>' in (
            html_out
        )
        assert html_out.count("theme-4.css") == 1
        assert '<script type="module" src="/build/assets/theme-4.css"' not in html_out

        # Missing entry and path traversal
        with pytest.raises(KeyError):
            vite.tags("src/nope.ts")
        with pytest.raises(ValueError):
            vite.tags("../secret.js")
        with pytest.raises(ValueError):
            vite.tags("javascript:alert(1)")

        # A rebuilt manifest (new mtime/size) is picked up without a restart (round-5 fix).
        new_manifest = {"src/app.ts": {"file": "assets/app-99.js", "isEntry": True}}
        _write(tmp_path / "build" / "manifest.json", json.dumps(new_manifest))
        assert "app-99.js" in str(vite.tags("src/app.ts"))
        vite.clear_cache()
        assert "app-99.js" in str(vite.tags("src/app.ts"))

        (tmp_path / "build" / "manifest.json").unlink()
        vite.clear_cache()
        assert vite.version() == ""
        with pytest.raises(FileNotFoundError):
            vite.tags("src/app.ts")

    @pytest.mark.parametrize("half_written", [None, '{"src/app'])
    def test_pages_keep_working_while_a_build_replaces_the_manifest(
        self, tmp_path: Path, half_written: str | None
    ) -> None:
        manifest = tmp_path / "build" / "manifest.json"
        _write(manifest, json.dumps({"src/app.ts": {"file": "assets/one.js"}}))
        vite = Vite(tmp_path, app_env="production")
        version = vite.version()

        if half_written is None:
            manifest.unlink()
        else:
            _write(manifest, half_written)
        assert vite.version() == version
        assert "assets/one.js" in vite.tags("src/app.ts")

        _write(manifest, json.dumps({"src/app.ts": {"file": "assets/second.js"}}))
        assert vite.version() != version
        assert "assets/second.js" in vite.tags("src/app.ts")

    @pytest.mark.parametrize("app_env", ["local", "production"])
    def test_version_is_empty_during_the_first_build(self, tmp_path: Path, app_env: str) -> None:
        _write(tmp_path / "build" / "manifest.json", '{"src/app')
        assert Vite(tmp_path, app_env=app_env).version() == ""


class TestHeadAndJsonLd:
    def test_head_builder_immutability_and_tags(self) -> None:
        cfg = HeadConfig(
            site_name="Karu",
            title_template="{title} | {site}",
            default_description="Default desc",
            default_image="https://example.com/default.png",
            twitter_site="@karupy",
        )
        base = Head(cfg, nonce_fn=lambda: "csp-nonce")
        page = (
            base.title("Docs & <Guides>")
            .description("Learn Karu")
            .canonical(canonical_url("https://example.com/docs"))
            .robots("index, follow")
            .theme_color(ThemeColor("#ffffff", media="(prefers-color-scheme: light)"))
            .icon(Icon("/favicon.ico", sizes="32x32", type="image/x-icon"))
            .icon(apple_touch_icon("/apple.png"))
            .preload(Preload("/fonts/inter.woff2", as_="font", type="font/woff2", crossorigin=""))
            .feed(rss("/feed.xml", title="Blog RSS"))
            .feed(atom("/atom.xml", title="Blog Atom"))
            .image(Image("https://example.com/og.png", alt="OG", width=1200, height=630))
            .link(Link("alternate", "https://example.com/de/docs", hreflang="de"))
            .og("type", "article")
            .twitter("creator", "@author")
        )
        # Base was not mutated
        assert "<title>Karu</title>" in str(base.render())

        rendered = str(page.render())
        assert "<title>Docs &amp; &lt;Guides&gt; | Karu</title>" in rendered
        assert '<meta name="description" content="Learn Karu">' in rendered
        assert '<meta name="robots" content="index, follow">' in rendered
        assert 'name="theme-color" content="#ffffff" media="(prefers-color-scheme: light)"' in (
            rendered
        )
        assert '<link rel="canonical" href="https://example.com/docs">' in rendered
        assert '<link rel="apple-touch-icon" href="/apple.png" sizes="180x180">' in rendered
        assert (
            '<link rel="alternate" type="application/rss+xml" title="Blog RSS" href="/feed.xml">'
            in (rendered)
        )
        assert (
            '<link rel="alternate" type="application/atom+xml" title="Blog Atom" href="/atom.xml">'
            in rendered
        )
        assert '<meta property="og:image" content="https://example.com/og.png">' in rendered
        assert '<meta property="og:image:width" content="1200">' in rendered
        assert '<meta property="og:type" content="article">' in rendered
        assert '<meta name="twitter:site" content="@karupy">' in rendered
        assert '<meta name="twitter:creator" content="@author">' in rendered
        assert '<meta name="twitter:card" content="summary_large_image">' in rendered

        assert "\n".join(page.tags()) == rendered

        # Feed / Icon raw constructor strings
        minimal = str(Head().feed(Feed("/f.xml")).title("Solo", raw=True).render())
        assert "<title>Solo</title>" in minimal

    def test_paginated_and_error_page(self) -> None:
        pager = Paginator(items=[1, 2], total=10, per_page=2, current_page=2)
        rendered = str(
            Head().paginated(pager, lambda p: f"https://example.com/posts?page={p}").render()
        )
        assert '<link rel="prev" href="https://example.com/posts?page=1">' in rendered
        assert '<link rel="next" href="https://example.com/posts?page=3">' in rendered

        simple = SimplePaginator(items=[1], per_page=1, current_page=1, has_more=True)
        simple_html = str(Head().paginated(simple, lambda p: f"/items?page={p}").render())
        assert 'rel="prev"' not in simple_html
        assert '<link rel="next" href="/items?page=2">' in simple_html

        err = str(error_page(404).render())
        assert "<title>404 Not Found</title>" in err
        assert '<meta name="robots" content="noindex, nofollow">' in err

    @pytest.mark.parametrize(
        "bad_url",
        [
            "javascript:alert(1)",
            "JaVaScRiPt:alert(1)",
            "vbscript:msgbox(1)",
            "data:text/html,<script>alert(1)</script>",
            "file:///etc/passwd",
            "//evil.example.com/x.png",
            "https://example.com/a\r\nX: 1",
            "https://example.com/a\x00b",
            "https://example.com/a\\b",
            "",
        ],
    )
    def test_guard_url_rejects_unsafe_values(self, bad_url: str) -> None:
        with pytest.raises(ValueError):
            guard_url(bad_url)
        with pytest.raises(ValueError):
            Head().canonical(bad_url)

    def test_guard_url_text_head_valid_and_invalid(self) -> None:
        assert guard_url("https://example.com/posts/a:b?x=1") == "https://example.com/posts/a:b?x=1"
        assert guard_url("http://localhost:8000/page") == "http://localhost:8000/page"
        assert guard_url("/assets/logo.png") == "/assets/logo.png"
        assert guard_url("relative/path.css") == "relative/path.css"

        for bad_text in ("ok\x00bad", "line1\nline2", "line1\rline2"):
            with pytest.raises(ValueError):
                guard_text(bad_text)
            with pytest.raises(ValueError):
                guard_head(bad_text)

    def test_jsonld_xss_escaping_and_builders(self) -> None:
        evil = "</script><script>alert('xss')</script>&\u2028\u2029"
        head = Head(nonce_fn=lambda: "n1").json_ld(
            jsonld.article(
                evil,
                url="https://example.com/post",
                author="Alice",
                publisher=jsonld.organization(
                    "Karu", url="https://example.com", same_as=["https://x.com/k"]
                ),
            )
        )
        rendered = str(head.render())
        assert '<script type="application/ld+json" nonce="n1">' in rendered
        assert "</script><script>" not in rendered
        assert "\\u003c/script\\u003e" in rendered
        assert "\\u0026" in rendered
        assert "\\u2028" in rendered
        assert "\\u2029" in rendered

        ws = jsonld.website(
            "Karu", "https://example.com", search_url_template="https://example.com/s?q={q}"
        )
        assert ws["@type"] == "WebSite"
        assert ws["potentialAction"]["@type"] == "SearchAction"

        bc = jsonld.breadcrumb_list([("Home", "/"), {"name": "Docs", "url": "/docs"}])
        assert bc["@type"] == "BreadcrumbList"
        assert len(bc["itemListElement"]) == 2
        assert bc["itemListElement"][1]["position"] == 2

        prod = jsonld.product(
            "Book",
            brand="Karu",
            price="19.99",
            currency="USD",
            availability="https://schema.org/InStock",
        )
        assert prod["@type"] == "Product"
        assert prod["offers"]["priceCurrency"] == "USD"

        faq = jsonld.faq_page([("Q1?", "A1."), {"question": "Q2?", "answer": "A2."}])
        assert faq["@type"] == "FAQPage"
        assert len(faq["mainEntity"]) == 2

        ev = jsonld.event("Conf", "2026-10-01", location="Vienna", organizer="Karu Org")
        assert ev["@type"] == "Event"
        assert ev["location"] == {"@type": "Place", "name": "Vienna"}
        assert ev["organizer"] == {"@type": "Organization", "name": "Karu Org"}


class TestPublicAssetUrls:
    def test_the_address_changes_with_the_content(self, tmp_path: Path) -> None:
        css = _write(tmp_path / "css" / "app.css", "body{}")
        assets = VendorAssets(tmp_path)
        first = assets.public_url("css/app.css")
        assert first.startswith("/static/css/app.css?v=")
        assert assets.public_url("/css/app.css") == first
        assert assets.public_url("css/app.css", prefix="/assets/").startswith("/assets/css/")
        _write(css, "body{color:red}")
        assert assets.public_url("css/app.css") != first

    @pytest.mark.parametrize("path", ["css/missing.css", "../secret.txt", ".env"])
    def test_only_a_file_of_public_gets_a_hash(self, tmp_path: Path, path: str) -> None:
        _write(tmp_path / "public" / ".env", "KEY=1")
        _write(tmp_path / "secret.txt", "no")
        assert "?v=" not in VendorAssets(tmp_path / "public").public_url(path)
