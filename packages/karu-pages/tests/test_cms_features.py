"""Comprehensive tests for all karu-pages CMS features, components, and integrations."""

from __future__ import annotations

import html
import json
import struct
import zlib
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import sqlalchemy as sa
from karu import Options, Registrar, dates, db
from karu.config import read_testing_env
from pages_app import Browser, app_options, create_user, extract_meta_csrf, sign_in

from karu_pages import (
    FormSubmission,
    FormSubmitted,
    Page,
    PageDeleted,
    PagePublished,
    PageSaved,
    PagesImported,
    PagesPackage,
    PageUnpublished,
    SnapshotRestored,
    SyncedBlock,
    SyncedBlockSaved,
    anyone,
    builtin_components,
    export_bundle,
    import_bundle,
    list_snapshots,
    normalize_slug,
    render_blocks,
    render_richtext,
    restore_snapshot,
    run_scheduled_publications,
)
from karu_pages.blocks import is_valid_slug, video_source_info
from karu_pages.csp import page_csp
from karu_pages.models import MediaAsset, PageRedirect
from karu_pages.navigation import MenuValidationError, validate_menu_items
from karu_pages.settings import DEFAULT_ALLOWED_EMBED_HOSTS


def _csrf(html: str) -> str:
    for marker in ('name="csrf-token" content="', 'name="_token" value="'):
        if marker in html:
            start = html.index(marker) + len(marker)
            return html[start : html.index('"', start)]
    raise AssertionError("No CSRF token found in HTML")


def _tiny_png() -> bytes:
    """Build a valid 1x1 RGB PNG image in pure Python."""

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00\xff\x00\x00")
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def test_richtext_markdown_and_xss_safety() -> None:
    html = str(
        render_richtext(
            "## Hello <script>alert(1)</script>\n\n"
            "Use **bold**, *italic*, `<code>`, [ok](https://example.com) and "
            "[bad](javascript:alert(1)).\n\n"
            "- First item\n"
            "- Second item\n\n"
            "1. Step one\n"
            "2. Step two\n\n"
            "> Wise quote"
        )
    )
    assert "<h2>Hello &lt;script&gt;alert(1)&lt;/script&gt;</h2>" in html
    assert "<strong>bold</strong>" in html
    assert "<em>italic</em>" in html
    assert "<code>&lt;code&gt;</code>" in html
    assert 'href="https://example.com"' in html
    assert "javascript:" not in html
    assert "<ul><li>First item</li><li>Second item</li></ul>" in html
    assert "<ol><li>Step one</li><li>Step two</li></ol>" in html
    assert "<blockquote><p>Wise quote</p></blockquote>" in html


def test_nested_slugs_and_video_embed_allowlist() -> None:
    assert normalize_slug("docs/Getting_Started/v2/") == "docs/getting-started/v2"
    assert normalize_slug("Pricing_2026 / Pro") == "pricing-2026-pro"
    assert is_valid_slug("docs/getting-started")
    assert not is_valid_slug("_media/hack")
    assert not is_valid_slug("a/b/c/d/e/f/g")

    yt = video_source_info("https://youtu.be/dQw4w9WgXcQ", DEFAULT_ALLOWED_EMBED_HOSTS)
    assert yt == {"kind": "embed", "src": "https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ"}
    vm = video_source_info("https://vimeo.com/123456789", DEFAULT_ALLOWED_EMBED_HOSTS)
    assert vm == {"kind": "embed", "src": "https://player.vimeo.com/video/123456789"}
    mp4 = video_source_info("/videos/demo.mp4", DEFAULT_ALLOWED_EMBED_HOSTS)
    assert mp4 == {"kind": "file", "src": "/videos/demo.mp4"}
    assert video_source_info("https://evil.example/embed/1", DEFAULT_ALLOWED_EMBED_HOSTS) is None


async def test_staged_draft_optimistic_lock_caching_etag_and_redirects() -> None:
    """Published edits stay staged, stale versions return 409, ETag returns 304, renames 301."""
    async with (
        Browser(app_options(PagesPackage(can_edit=anyone, cache_ttl=300))) as client,
        client.refresh_database(),
    ):
        await create_user(client, email="editor@example.com")
        await sign_in(client, email="editor@example.com")

        # Create & publish v1
        csrf = _csrf((await client.get("/builder/new")).text)
        created = await client.post(
            "/builder/new",
            data={"_token": csrf, "title": "Launch v1", "slug": "launch-v1", "preset": "blank"},
        )
        created.assert_status(303)
        page_id = int(created.headers["location"].rstrip("/").split("/")[-2])
        edit_csrf = _csrf((await client.get(f"/builder/{page_id}/edit")).text)

        pub = await client.post(
            f"/builder/{page_id}/publish",
            json={},
            headers={"X-CSRF-Token": edit_csrf, "Accept": "application/json"},
        )
        pub.assert_ok()
        ver = pub.json()["version"]

        # Public page returns 200 with ETag; second GET with If-None-Match returns 304.
        live1 = await client.get("/pages/launch-v1")
        live1.assert_ok().assert_see("Launch v1")
        etag1 = live1.headers["etag"]
        assert etag1.startswith('W/"')
        (await client.get("/pages/launch-v1", headers={"If-None-Match": etag1})).assert_status(304)

        # Save draft v2 while published -> live public still serves v1, preview serves v2!
        saved = await client.put(
            f"/builder/{page_id}",
            json={
                "title": "Launch v2 Draft",
                "og_image": "https://cdn.example.com/og.png",
                "version": ver,
                "blocks": [{"type": "heading", "props": {"text": "Draft Headline"}}],
            },
            headers={"X-CSRF-Token": edit_csrf, "Accept": "application/json"},
        )
        saved.assert_ok()
        assert saved.json()["has_unpublished_changes"] is True
        new_ver = saved.json()["version"]
        assert new_ver == ver + 1

        # Optimistic lock rejects stale version with 409 Conflict.
        stale = await client.put(
            f"/builder/{page_id}",
            json={"title": "Stale Overwrite", "version": ver},
            headers={"X-CSRF-Token": edit_csrf, "Accept": "application/json"},
        )
        stale.assert_status(409)

        # Public still serves Launch v1; preview shows Launch v2 Draft!
        (await client.get("/pages/launch-v1")).assert_ok().assert_see("Launch v1").assert_dont_see(
            "Draft Headline"
        )
        (await client.get(f"/builder/{page_id}/preview")).assert_ok().assert_see("Draft Headline")

        # Promote staged changes live -> public now serves v2 + OG image + new ETag!
        pub2 = await client.post(
            f"/builder/{page_id}/publish",
            json={},
            headers={"X-CSRF-Token": edit_csrf, "Accept": "application/json"},
        )
        pub2.assert_ok()
        assert pub2.json()["has_unpublished_changes"] is False
        live2 = await client.get("/pages/launch-v1")
        live2.assert_ok().assert_see("Draft Headline").assert_see(
            'content="https://cdn.example.com/og.png"'
        )
        assert live2.headers["etag"] != etag1

        # Rename published slug launch-v1 -> launch-v2 -> launch-v3 -> automatic flattened 301s!
        v_cur = pub2.json()["version"]
        r2 = await client.put(
            f"/builder/{page_id}",
            json={"slug": "launch-v2", "version": v_cur},
            headers={"X-CSRF-Token": edit_csrf, "Accept": "application/json"},
        )
        r2.assert_ok()
        r3 = await client.put(
            f"/builder/{page_id}",
            json={"slug": "launch-v3", "version": r2.json()["version"]},
            headers={"X-CSRF-Token": edit_csrf, "Accept": "application/json"},
        )
        r3.assert_ok()

        (await client.get("/pages/launch-v1")).assert_status(301)
        assert (await client.get("/pages/launch-v1")).headers["location"] == "/pages/launch-v3"
        assert (await client.get("/pages/launch-v2")).headers["location"] == "/pages/launch-v3"
        (await client.get("/pages/launch-v3")).assert_ok().assert_see("Draft Headline")


async def test_media_upload_library_serving_and_validation() -> None:
    """Valid raster images upload to Karu storage and serve publicly; SVGs are rejected."""
    async with (
        Browser(app_options(PagesPackage(can_edit=anyone))) as client,
        client.refresh_database(),
    ):
        await create_user(client, email="media@example.com")
        await sign_in(client, email="media@example.com")

        csrf = _csrf((await client.get("/builder/media")).text)
        png = _tiny_png()
        up = await client.post(
            "/builder/media",
            files={"file": ("banner.png", png, "image/png")},
            data={"alt": "Hero banner"},
            headers={"X-CSRF-Token": csrf, "Accept": "application/json"},
        )
        up.assert_status(201)
        item = up.json()["item"]
        assert item["content_type"] == "image/png"
        assert item["url"].startswith("/pages/_media/")

        # Reject SVG (XSS vector) even if masquerading as image/png
        bad = await client.post(
            "/builder/media",
            files={"file": ("evil.png", b"<svg onload=alert(1)></svg>", "image/png")},
            headers={"X-CSRF-Token": csrf, "Accept": "application/json"},
        )
        bad.assert_status(422)

        # Public URL serves PNG bytes with immutable cache header
        served = await client.get(item["url"])
        served.assert_ok()
        assert served.content == png
        assert "immutable" in served.headers.get("cache-control", "")

        # JSON media picker lists it; delete removes it
        listed = await client.get("/builder/media", headers={"Accept": "application/json"})
        listed.assert_ok()
        assert len(listed.json()["items"]) == 1

        (
            await client.post(
                f"/builder/media/{item['id']}/delete",
                headers={"X-CSRF-Token": csrf, "Accept": "application/json"},
            )
        ).assert_ok()
        (await client.get(item["url"])).assert_not_found()


async def test_synced_blocks_and_cycle_protection() -> None:
    """Editing a synced section updates embedded pages immediately and blocks cycles."""
    async with (
        Browser(app_options(PagesPackage(can_edit=anyone))) as client,
        client.refresh_database(),
    ):
        await create_user(client, email="sync@example.com")
        await sign_in(client, email="sync@example.com")

        csrf = _csrf((await client.get("/builder/synced-blocks/new")).text)
        res = await client.post(
            "/builder/synced-blocks/new",
            data={"_token": csrf, "name": "Promo Banner", "slug": "promo-banner"},
        )
        res.assert_status(303)
        editor_url = res.headers["location"]
        save_url = editor_url.removesuffix("/edit")
        promo = {"title": "Promo Banner", "slug": "promo-banner"}
        token = {"X-CSRF-Token": extract_meta_csrf((await client.get(editor_url)).text)}
        spring = [{"type": "heading", "props": {"text": "Spring Promo"}}]
        saved = await client.put(save_url, json={**promo, "blocks": spring}, headers=token)
        saved.assert_ok()

        # Reject direct self-cycle
        itself = [{"type": "synced-block", "props": {"synced_slug": "promo-banner"}}]
        self_cycle = await client.put(save_url, json={**promo, "blocks": itself}, headers=token)
        self_cycle.assert_status(422)

        async with client.app.scope(), db.session() as session:
            sb = (
                await session.scalars(
                    sa.select(SyncedBlock).where(SyncedBlock.slug == "promo-banner")
                )
            ).first()
            assert sb is not None
            page = Page(
                title="Landing",
                slug="landing",
                status="published",
                blocks=[
                    {"id": "s1", "type": "synced-block", "props": {"synced_slug": "promo-banner"}}
                ],
            )
            session.add(page)
            await session.flush()

        (await client.get("/pages/landing")).assert_ok().assert_see("Spring Promo")

        # Update synced section -> public cache is busted automatically!
        summer = [{"type": "heading", "props": {"text": "Summer Sale"}}]
        upd = await client.put(save_url, json={**promo, "blocks": summer}, headers=token)
        upd.assert_ok()
        (await client.get("/pages/landing")).assert_ok().assert_see("Summer Sale")

        # Indirect A -> B -> A cycle renders cleanly without infinite recursion
        async with client.app.scope():
            async with db.session() as session:
                session.add_all(
                    [
                        SyncedBlock(
                            name="A",
                            slug="cyc-a",
                            blocks=[
                                {
                                    "id": "a",
                                    "type": "synced-block",
                                    "props": {"synced_slug": "cyc-b"},
                                }
                            ],
                        ),
                        SyncedBlock(
                            name="B",
                            slug="cyc-b",
                            blocks=[
                                {
                                    "id": "b",
                                    "type": "synced-block",
                                    "props": {"synced_slug": "cyc-a"},
                                }
                            ],
                        ),
                    ]
                )
            html = str(
                await render_blocks(
                    [{"id": "root", "type": "synced-block", "props": {"synced_slug": "cyc-a"}}],
                    editing=True,
                )
            )
            assert "cyc-a" in html


async def test_form_block_submission_validation_honeypot_and_events() -> None:
    """Contact form blocks validate CSRF & fields, store submissions, and emit FormSubmitted."""
    captured: list[object] = []

    def _register(r: Registrar) -> None:
        r.listen(FormSubmitted, lambda ev: captured.append(ev))

    opts = Options(
        env=read_testing_env(),
        packages=(PagesPackage(can_edit=anyone),),
        users=app_options(PagesPackage(can_edit=anyone)).users,
        migrations=app_options(PagesPackage(can_edit=anyone)).migrations,
        register=_register,
    )
    async with Browser(opts) as client, client.refresh_database():
        await create_user(client, email="owner@example.com")
        await sign_in(client, email="owner@example.com")

        async with client.app.scope(), db.session() as session:
            session.add(
                Page(
                    title="Contact",
                    slug="contact",
                    status="published",
                    blocks=[
                        {
                            "id": "frm_main",
                            "type": "form",
                            "props": {
                                "heading": "Contact us",
                                "description": "",
                                "submit_label": "Send",
                                "success_message": "Received!",
                                "fields": [
                                    {
                                        "name": "name",
                                        "label": "Name",
                                        "kind": "text",
                                        "required": True,
                                    },
                                    {
                                        "name": "email",
                                        "label": "Email",
                                        "kind": "email",
                                        "required": True,
                                    },
                                ],
                            },
                        }
                    ],
                )
            )

        page_resp = await client.get("/pages/contact")
        page_resp.assert_ok().assert_see("Contact us")
        # Bad email -> 422 JSON error
        bad = await client.post(
            "/pages/_forms/frm_main/contact",
            data={"name": "Ada", "email": "not-an-email"},
            headers={"Accept": "application/json"},
        )
        bad.assert_status(422)

        # Honeypot filled -> silent 201, NOT stored
        spam = await client.post(
            "/pages/_forms/frm_main/contact",
            data={
                "name": "Bot",
                "email": "bot@example.com",
                "_kp_hp": "http://spam",
            },
            headers={"Accept": "application/json"},
        )
        spam.assert_status(201)
        assert len(captured) == 0

        # Valid submission -> stored + FormSubmitted dispatched + visible in /builder/submissions
        ok = await client.post(
            "/pages/_forms/frm_main/contact",
            data={"name": "Ada Lovelace", "email": "ada@example.com"},
            headers={"Accept": "application/json"},
        )
        ok.assert_status(201)
        assert len(captured) == 1
        assert isinstance(captured[0], FormSubmitted)
        assert captured[0].data["email"] == "ada@example.com"

        subs_page = await client.get("/builder/submissions")
        subs_page.assert_ok().assert_see("Ada Lovelace").assert_see("ada@example.com")
        async with client.app.scope(), db.session(read_only=True) as session:
            count = len((await session.scalars(sa.select(FormSubmission))).all())
        assert count == 1


async def test_shareable_signed_preview_snapshot_preview_sitemap_and_homepage() -> None:
    """Signed draft previews work without login; snapshot preview, sitemap, and homepage work."""
    pkg = PagesPackage(can_edit=anyone, mount_homepage=True, enable_sitemap=True)
    async with Browser(app_options(pkg)) as client, client.refresh_database():
        await create_user(client, email="seo@example.com")
        await sign_in(client, email="seo@example.com")

        async with client.app.scope(), db.session() as session:
            home = Page(
                title="Welcome Home",
                slug="home",
                status="published",
                is_homepage=True,
                blocks=[{"id": "h1", "type": "heading", "props": {"text": "Site Homepage"}}],
            )
            secret = Page(
                title="Hidden Landing",
                slug="hidden",
                status="published",
                noindex=True,
                blocks=[],
            )
            draft = Page(
                title="Upcoming Launch",
                slug="upcoming",
                status="draft",
                blocks=[{"id": "d1", "type": "heading", "props": {"text": "Secret Draft"}}],
            )
            session.add_all([home, secret, draft])
            await session.flush()
            draft_id = draft.id

        # Root homepage mounts published is_homepage=True page
        (await client.get("/")).assert_ok().assert_see("Site Homepage")

        # Sitemap includes 'home' (as /), excludes draft 'upcoming' and noindex 'hidden'
        sm = await client.get("/pages/sitemap.xml")
        sm.assert_ok()
        assert "application/xml" in sm.headers["content-type"]
        assert "<loc>" in sm.text
        assert "/pages/hidden" not in sm.text
        assert "/pages/upcoming" not in sm.text

        # Generate signed preview URL for draft, then sign out and open it anonymously!
        edit_csrf = _csrf((await client.get(f"/builder/{draft_id}/edit")).text)
        share_res = await client.post(
            f"/builder/{draft_id}/share-preview",
            json={"hours": 24},
            headers={"X-CSRF-Token": edit_csrf, "Accept": "application/json"},
        )
        share_res.assert_status(201)
        signed_url = share_res.json()["url"]

        # Create a snapshot and verify snapshot preview works while signed in
        snap_res = await client.post(
            f"/builder/{draft_id}/snapshots",
            json={"note": "Before sharing"},
            headers={"X-CSRF-Token": edit_csrf, "Accept": "application/json"},
        )
        snap_res.assert_status(201)
        preview_url = snap_res.json()["snapshot"]["preview_url"]
        (await client.get(preview_url)).assert_ok().assert_see("Secret Draft").assert_see(
            "Snapshot preview"
        )

        # Sign out -> anonymous stakeholder can view signed preview, tampered signature is 403!
        logout_csrf = _csrf((await client.get("/builder")).text)
        await client.post("/builder/logout", data={"_token": logout_csrf})
        signed_resp = (
            (await client.get(signed_url))
            .assert_ok()
            .assert_see("Secret Draft")
            .assert_see("noindex")
        )
        assert "Back to editor" not in signed_resp.text
        assert f"/builder/{draft_id}/edit" not in signed_resp.text
        (await client.get(signed_url + "tampered")).assert_status(403)


async def test_scheduling_multilocale_nested_slugs_pagination_and_events() -> None:
    """Scheduled publish/unpublish, multi-locale nested slugs, pagination, and all events work."""
    events_seen: list[str] = []

    def _register(r: Registrar) -> None:
        for ev_cls in (
            PageSaved,
            PagePublished,
            PageUnpublished,
            PageDeleted,
            PagesImported,
            SnapshotRestored,
            SyncedBlockSaved,
        ):
            r.listen(ev_cls, lambda ev, name=ev_cls.__name__: events_seen.append(name))

    from pathlib import Path

    import karu_pages

    base = app_options(PagesPackage(can_edit=anyone, per_page=2))
    opts = Options(
        env=base.env,
        packages=base.packages,
        users=base.users,
        migrations=base.migrations,
        locales_path=str(Path(karu_pages.__file__).parent / "locales"),
        register=_register,
    )
    async with Browser(opts) as client, client.refresh_database():
        # Verify scheduled task is registered on App.schedule
        assert any(
            client.app.schedule.key_of(t) == "pages:scheduled-publications"
            for t in client.app.schedule.tasks
        )

        await create_user(client, email="intl@example.com")
        await sign_in(client, email="intl@example.com")

        # Multi-locale nested slug: same slug 'docs/intro' in 'en' and 'es'
        now = dates.now()
        async with client.app.scope(), db.session() as session:
            p_en = Page(
                title="Intro EN",
                slug="docs/intro",
                locale="en",
                status="published",
                blocks=[
                    {
                        "id": "e1",
                        "type": "heading",
                        "props": {
                            "eyebrow": "",
                            "text": "English Docs",
                            "level": "h2",
                            "align": "left",
                        },
                        "slots": {},
                    }
                ],
            )
            p_es = Page(
                title="Intro ES",
                slug="docs/intro",
                locale="es",
                status="published",
                blocks=[
                    {
                        "id": "s1",
                        "type": "heading",
                        "props": {
                            "eyebrow": "",
                            "text": "Documentación ES",
                            "level": "h2",
                            "align": "left",
                        },
                        "slots": {},
                    }
                ],
            )
            due_pub = Page(
                title="Campaign",
                slug="campaign",
                status="draft",
                publish_at=now - timedelta(minutes=5),
                blocks=[],
            )
            due_unpub = Page(
                title="Expired Promo",
                slug="expired",
                status="published",
                unpublish_at=now - timedelta(minutes=5),
                blocks=[],
            )
            session.add_all([p_en, p_es, due_pub, due_unpub])

        (
            await client.get("/pages/docs/intro", headers={"Accept-Language": "en"})
        ).assert_ok().assert_see("English Docs")
        (
            await client.get("/pages/docs/intro", headers={"Accept-Language": "es"})
        ).assert_ok().assert_see("Documentación ES")

        # Pagination on /builder (4 pages, per_page=2 -> 2 pages)
        page1 = (await client.get("/builder?page=1")).assert_ok()
        page1.assert_see("Page 1 / 2")
        page2 = (await client.get("/builder?page=2")).assert_ok()
        page2.assert_see("Page 2 / 2")

        # Scheduled publish/unpublish runner & CLI command
        async with client.app.scope():
            report = await run_scheduled_publications()
            assert report.published == ("campaign",)
            assert report.unpublished == ("expired",)
        (await client.get("/pages/campaign")).assert_ok()
        (await client.get("/pages/expired")).assert_not_found()
        (await client.command().run("pages:schedule-run")).assert_success()

        # Multi-locale bundle export/import preserves locales and emits events.
        async with client.app.scope():
            bundle = await export_bundle(slugs=["docs/intro"])
            assert len(bundle["pages"]) == 2
            bundle["pages"][0]["title"] = "Intro EN Updated"
            imp = await import_bundle(bundle)
            assert imp.updated == ("docs/intro",)
            snaps = await list_snapshots(slug="docs/intro")
            await restore_snapshot(snaps[0].id)

        assert "PagePublished" in events_seen
        assert "PageUnpublished" in events_seen
        assert "PagesImported" in events_seen
        assert "SnapshotRestored" in events_seen
        assert len(builtin_components()) == 22


def test_a_short_video_host_allows_the_frame_of_its_player() -> None:
    hosts = ("youtu.be", "vimeo.com", "loom.com")

    policy = page_csp(hosts)

    for link in ("https://youtu.be/dQw4w9WgXcQ", "https://vimeo.com/123456789"):
        video = video_source_info(link, hosts)
        assert video is not None
        assert f"https://{urlsplit(video['src']).hostname}" in policy.split("frame-src ")[1]
    assert "https://www.loom.com" in policy


async def test_the_redirect_form_only_saves_redirects_that_work() -> None:
    async with (
        Browser(app_options(PagesPackage(can_edit=anyone))) as client,
        client.refresh_database(),
        client.app.scope(),
    ):
        await create_user(client)
        await sign_in(client)
        token = (
            (await client.get("/builder/redirects"))
            .text.split('name="_token" value="')[1]
            .split('"')[0]
        )
        async with db.session() as session:
            for slug, status in (("lisbon", "published"), ("porto", "draft")):
                session.add(Page(title=slug, slug=slug, status=status, blocks=[]))

        async def add(old: str, new: str) -> str:
            sent = {"_token": token, "from_slug": old, "to_slug": new, "locale": "en"}
            response = await client.post("/builder/redirects", data=sent)
            response.assert_redirect("/builder/redirects")
            return html.unescape((await client.get("/builder/redirects")).text)

        assert "There is no page at /pages/guides/lisbon." in await add("old", "guides/lisbon")
        assert "A published page is at /pages/lisbon" in await add("lisbon", "porto")
        # Typed with the path shown beside the box, and saved without it.
        listed = await add("/pages/old-lisbon", "/pages/lisbon")
        assert "Redirect saved." in listed
        assert "<code>/pages/old-lisbon</code>" in listed
        moved = await client.get("/pages/old-lisbon")
        moved.assert_redirect("/pages/lisbon")

        replaced = await add("old-lisbon", "porto")
        assert "replaces the one from /pages/old-lisbon to /pages/lisbon." in replaced
        assert "/pages/porto isn't published yet" in replaced


async def test_redirects_are_checked_where_they_end_and_shown_with_the_app_path() -> None:
    options = app_options(PagesPackage(can_edit=anyone), APP_URL="https://example.com/cms/")
    async with Browser(options) as client, client.refresh_database(), client.app.scope():
        client.acting_as(await create_user(client))
        text = (await client.get("/builder/redirects")).text
        token = text.split('name="_token" value="')[1].split('"')[0]
        async with db.session() as session:
            session.add(Page(title="About", slug="about", status="published", blocks=[]))
            session.add(PageRedirect(locale="en", from_slug="a", to_slug="gone"))

        async def add(old: str, new: str, locale: str = "en") -> str:
            sent = {"_token": token, "from_slug": old, "to_slug": new, "locale": locale}
            await client.post("/builder/redirects", data=sent)
            return html.unescape((await client.get("/builder/redirects")).text)

        assert "There is no page at /cms/pages/gone." in await add("x", "a")
        assert "There is no page at /cms/pages/about." in await add("sobre", "about", "es")
        assert "There is no page at /cms/pages/pages/about." in await add("y", "pages/about")
        assert "Redirect saved." in await add("/cms/pages/old", "/pages/about")


@pytest.mark.parametrize("driver", ["memory", "file"])
async def test_a_command_says_when_a_running_server_keeps_the_old_page(
    driver: str, tmp_path: Path
) -> None:
    options = app_options(CACHE_DRIVER=driver, CACHE_PATH=str(tmp_path))
    async with Browser(options) as client, client.refresh_database():
        async with client.app.scope(), db.session() as session:
            session.add(Page(title="About", slug="about", blocks=[]))

        result = await client.command().run("pages:publish", "about")

        result.assert_success()
        assert ("keeps its own copy" in result.output) == (driver == "memory")


async def test_the_editor_gets_a_zone_name_that_a_browser_knows() -> None:
    from dataclasses import replace

    options = replace(
        app_options(PagesPackage(can_edit=anyone)),
        configure=lambda cfg, _: replace(cfg, app=replace(cfg.app, timezone="Z")),
    )
    async with Browser(options) as client, client.refresh_database(), client.app.scope():
        client.acting_as(await create_user(client))
        async with db.session() as session:
            page = Page(title="About", slug="about", blocks=[])
            session.add(page)

        editor = (await client.get(f"/builder/{page.id}/edit")).text
        data = json.loads(editor.split('id="kp-bootstrap">', 1)[1].split("</script>", 1)[0])
        assert data["time_zone"] == "UTC"


async def test_schedule_times_are_in_the_app_zone_and_a_past_one_is_refused() -> None:
    from dataclasses import replace

    options = replace(
        app_options(PagesPackage(can_edit=anyone)),
        configure=lambda cfg, _: replace(cfg, app=replace(cfg.app, timezone="Europe/Vienna")),
    )
    async with Browser(options) as client, client.refresh_database(), client.app.scope():
        client.acting_as(await create_user(client))
        async with db.session() as session:
            page = Page(title="About", slug="about", blocks=[])
            page.publish_at = dates.now().replace(year=2040, month=7, day=1, hour=10, minute=0)
            session.add(page)
            # A date that stands for "never" has no year in a zone ahead of UTC.
            never = dates.now().replace(year=9999, month=12, day=31, hour=23, minute=30)
            session.add(Page(title="Never", slug="never", blocks=[], unpublish_at=never))

        listed = (await client.get("/builder")).text
        assert "2040-07-01 12:00 Europe/Vienna" in listed
        assert "9999-12-31 23:30 UTC" in listed
        editor = (await client.get(f"/builder/{page.id}/edit")).text
        data = json.loads(editor.split('id="kp-bootstrap">', 1)[1].split("</script>", 1)[0])
        assert data["time_zone"] == "Europe/Vienna"

        refused = await client.put(
            f"/builder/{page.id}",
            json={"version": 1, "unpublish_at": "2020-01-01T00:00:00Z"},
            headers={"x-csrf-token": extract_meta_csrf(editor)},
        )
        refused.assert_status(422)
        assert refused.json()["field"] == "unpublish_at"


def test_a_refused_sublink_names_the_link_it_is_under() -> None:
    items = [
        {"label": "Home", "url": "/"},
        {
            "label": "More",
            "children": [{"label": "Bad", "url": "javascript:alert(1)"}],
        },
    ]
    with pytest.raises(MenuValidationError) as refused:
        validate_menu_items(items)
    assert refused.value.field == "items.1.children.0.url"


async def test_the_new_synced_section_form_renders_without_warnings(
    caplog: pytest.LogCaptureFixture,
) -> None:
    options = app_options(PagesPackage(can_edit=anyone))
    async with Browser(options) as client, client.refresh_database(), client.app.scope():
        client.acting_as(await create_user(client))
        (await client.get("/builder/synced-blocks/new")).assert_status(200)
    assert "view.undefined" not in caplog.text


async def test_deleting_an_image_says_where_it_is_used() -> None:
    options = app_options(PagesPackage(can_edit=anyone), APP_URL="http://testserver")
    async with Browser(options) as client, client.refresh_database(), client.app.scope():
        client.acting_as(await create_user(client))
        async with db.session() as session:
            shared = MediaAsset(
                filename="shared.png",
                storage_path="shared.png",
                content_type="image/png",
                size_bytes=1,
            )
            used = MediaAsset(
                filename="used.png",
                storage_path="used.png",
                content_type="image/png",
                size_bytes=1,
            )
            unused = MediaAsset(
                filename="unused.png",
                storage_path="unused.png",
                content_type="image/png",
                size_bytes=1,
            )
            session.add_all([shared, used, unused])
        async with db.session() as session:
            image = {"id": "i", "type": "image", "props": {"src": f"/builder/media/{used.id}/file"}}
            session.add(Page(title="About us", slug="about", blocks=[image]))
            session.add(SyncedBlock(name="Banner", slug="banner", blocks=[image]))
            # The same number in an address that is not one of this app's images.
            other = {"src": f"https://cdn.example.com/builder/media/{unused.id}/file"}
            elsewhere = {"id": "j", "type": "image", "props": other}
            session.add(Page(title="Links", slug="links", blocks=[elsewhere]))
            social = f"http://testserver/pages/_media/{shared.id}"
            session.add(Page(title="News", slug="news", blocks=[], og_image=social))

        listed = html.unescape((await client.get("/builder/media")).text)
        assert "It will go missing from: About us (/about), Synced section: Banner." in listed
        assert "It will go missing from: News (/news)." in listed
        assert "No page, synced section, header or footer of the builder uses it." in listed
