"""Regression tests covering Round 1 CMS code review findings."""

from __future__ import annotations

import shutil
import struct
import subprocess
import zlib
from datetime import timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from karu import Options, dates, db
from pages_app import Browser, app_options, create_user, extract_meta_csrf, sign_in

import karu_pages
from karu_pages import (
    FormSubmission,
    Page,
    PageRedirect,
    PageSnapshot,
    PagesPackage,
    SyncedBlock,
    anyone,
    list_snapshots,
    run_scheduled_publications,
    snapshot_all_pages,
)
from karu_pages.snapshots import summarize_batches

_BIG_ID = 999999999999999999999999999


def _csrf(html: str) -> str:
    for marker in ('name="csrf-token" content="', 'name="_token" value="'):
        if marker in html:
            start = html.index(marker) + len(marker)
            return html[start : html.index('"', start)]
    raise AssertionError("No CSRF token found in HTML")


def _tiny_png() -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00\xff\x00\x00")
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


async def test_synced_block_with_form_and_map_assets_and_submission() -> None:
    """Forms & maps inside synced-blocks bypass shared cache, load assets, and accept submits."""
    async with (
        Browser(app_options(PagesPackage(can_edit=anyone, cache_ttl=300))) as client,
        client.refresh_database(),
    ):
        async with db.session() as session:
            session.add(
                SyncedBlock(
                    name="Shared Contact & Map",
                    slug="shared-contact",
                    blocks=[
                        {
                            "id": "blk_sync_form",
                            "type": "form",
                            "props": {
                                "heading": "Shared form",
                                "submit_label": "Send",
                                "success_message": "Received!",
                                "fields": [
                                    {
                                        "name": "email",
                                        "label": "Email",
                                        "kind": "email",
                                        "required": True,
                                    }
                                ],
                            },
                            "slots": {},
                        },
                        {
                            "id": "blk_sync_map",
                            "type": "map",
                            "props": {
                                "title": "HQ",
                                "lat": 48.2082,
                                "lng": 16.3738,
                                "zoom": 12,
                                "height": 320,
                                "style": "osm",
                                "custom_tile_url": "",
                                "open_first_popup": True,
                                "markers": [],
                            },
                            "slots": {},
                        },
                    ],
                )
            )
            page_blocks = [
                {
                    "id": "blk_ref",
                    "type": "synced-block",
                    "props": {"synced_slug": "shared-contact"},
                    "slots": {},
                }
            ]
            session.add(
                Page(
                    title="Synced Host",
                    slug="synced-host",
                    status="published",
                    blocks=page_blocks,
                    published_title="Synced Host",
                    published_description="",
                    published_og_image="",
                    published_blocks=page_blocks,
                    published_at=dates.now(),
                )
            )

        res = await client.get("/pages/synced-host")
        res.assert_status(200)
        assert res.headers["cache-control"].startswith("public")
        assert "map.js" in res.text
        assert "Shared form" in res.text

        submit = await client.post(
            "/pages/_forms/blk_sync_form/synced-host",
            data={"email": "hi@example.com"},
        )
        submit.assert_status(303)
        assert submit.headers["location"] == "/pages/synced-host#kp-sent-blk_sync_form"

        async with db.session(read_only=True) as session:
            subs = list((await session.scalars(sa.select(FormSubmission))).all())
        assert len(subs) == 1
        assert subs[0].data == {"email": "hi@example.com"}


async def test_synced_block_update_duplicate_slug_returns_422() -> None:
    """Renaming a synced section to an existing slug returns 422 cleanly (never 500)."""
    async with (
        Browser(app_options(PagesPackage(can_edit=anyone))) as client,
        client.refresh_database(),
    ):
        await create_user(client, email="editor@example.com")
        await sign_in(client, email="editor@example.com")

        async with db.session() as session:
            a = SyncedBlock(name="Alpha", slug="alpha", blocks=[])
            b = SyncedBlock(name="Beta", slug="beta", blocks=[])
            session.add_all([a, b])
            await session.flush()
            beta_id = b.id

        edit_page = await client.get(f"/builder/synced-blocks/{beta_id}/edit")
        edit_page.assert_status(200)
        csrf = extract_meta_csrf(edit_page.text)

        clash = await client.put(
            f"/builder/synced-blocks/{beta_id}",
            json={"title": "Beta", "slug": "alpha", "description": "", "blocks": []},
            headers={"X-CSRF-Token": csrf},
        )
        clash.assert_status(422)
        assert "already uses this slug" in clash.text


async def test_media_private_cache_control_and_upload_size_limit() -> None:
    """Builder media is private, public media is public, and oversized uploads fail 422."""
    async with (
        Browser(app_options(PagesPackage(can_edit=anyone, max_upload_bytes=128))) as client,
        client.refresh_database(),
    ):
        await create_user(client, email="editor@example.com")
        await sign_in(client, email="editor@example.com")

        csrf = _csrf((await client.get("/builder/media")).text)
        png = _tiny_png()
        assert len(png) <= 128

        up = await client.post(
            "/builder/media",
            files={"file": ("ok.png", png, "image/png")},
            headers={"Accept": "application/json", "X-CSRF-Token": csrf},
        )
        up.assert_status(201)
        asset_id = up.json()["item"]["id"]

        private_resp = await client.get(f"/builder/media/{asset_id}/file")
        private_resp.assert_status(200)
        assert private_resp.headers["cache-control"].startswith("private,")

        public_resp = await client.get(f"/pages/_media/{asset_id}")
        public_resp.assert_status(200)
        assert public_resp.headers["cache-control"].startswith("public,")

        oversized = png + b"x" * 200
        too_big = await client.post(
            "/builder/media",
            files={"file": ("big.png", oversized, "image/png")},
            headers={"Accept": "application/json", "X-CSRF-Token": csrf},
        )
        too_big.assert_status(422)


async def test_manual_redirect_chaining_loop_rejection_and_cross_locale_rename() -> None:
    """Manual redirects flatten chains without deleting target rules and reject loops."""
    async with (
        Browser(app_options(PagesPackage(can_edit=anyone))) as client,
        client.refresh_database(),
    ):
        await create_user(client, email="editor@example.com")
        await sign_in(client, email="editor@example.com")
        async with db.session() as session:  # the form only saves redirects to a page
            session.add(Page(title="C", slug="c", blocks=[]))

        csrf = _csrf((await client.get("/builder/redirects")).text)
        (
            await client.post(
                "/builder/redirects",
                data={
                    "_token": csrf,
                    "from_slug": "b",
                    "to_slug": "c",
                    "locale": "en",
                    "status_code": "301",
                },
            )
        ).assert_status(303)
        (
            await client.post(
                "/builder/redirects",
                data={
                    "_token": csrf,
                    "from_slug": "a",
                    "to_slug": "b",
                    "locale": "en",
                    "status_code": "301",
                },
            )
        ).assert_status(303)

        async with db.session(read_only=True) as session:
            rules = {
                r.from_slug: r.to_slug
                for r in (await session.scalars(sa.select(PageRedirect))).all()
            }
        assert rules == {"b": "c", "a": "c"}

        # Loop attempt c -> a must be rejected without writing c -> a
        loop_res = await client.post(
            "/builder/redirects",
            data={
                "_token": csrf,
                "from_slug": "c",
                "to_slug": "a",
                "locale": "en",
                "status_code": "301",
            },
        )
        loop_res.assert_status(303)
        page_after = await client.get("/builder/redirects")
        assert "loop" in page_after.text.lower()
        async with db.session(read_only=True) as session:
            rules_after = {
                r.from_slug: r.to_slug
                for r in (await session.scalars(sa.select(PageRedirect))).all()
            }
        assert rules_after == {"b": "c", "a": "c"}

        # Cross-locale rename must not create a redirect under the destination locale
        async with db.session() as session:
            p = Page(
                title="Origin",
                slug="origin",
                locale="en",
                status="published",
                blocks=[],
                published_title="Origin",
                published_blocks=[],
                published_at=dates.now(),
            )
            session.add(p)
            await session.flush()
            pid = p.id

        edit_csrf = _csrf((await client.get(f"/builder/{pid}/edit")).text)
        (
            await client.put(
                f"/builder/{pid}",
                json={"slug": "origen", "locale": "es", "version": 1},
                headers={"Accept": "application/json", "X-CSRF-Token": edit_csrf},
            )
        ).assert_status(200)

        async with db.session(read_only=True) as session:
            es_rules = list(
                (
                    await session.scalars(
                        sa.select(PageRedirect).where(PageRedirect.locale == "es")
                    )
                ).all()
            )
        assert es_rules == []


async def test_publish_and_unpublish_sync_schedule_and_locale_public_url() -> None:
    """Publish/unpublish payloads return cleared schedule fields and locale public_url."""
    async with (
        Browser(app_options(PagesPackage(can_edit=anyone))) as client,
        client.refresh_database(),
    ):
        await create_user(client, email="editor@example.com")
        await sign_in(client, email="editor@example.com")

        now = dates.now()
        async with db.session() as session:
            p = Page(
                title="Hola",
                slug="hola",
                locale="es",
                status="draft",
                blocks=[],
                publish_at=now + timedelta(days=1),
                unpublish_at=now + timedelta(days=2),
            )
            session.add(p)
            await session.flush()
            pid = p.id

        csrf = _csrf((await client.get(f"/builder/{pid}/edit")).text)
        pub = await client.post(
            f"/builder/{pid}/publish",
            json={},
            headers={"Accept": "application/json", "X-CSRF-Token": csrf},
        )
        pub.assert_status(200)
        pub_data = pub.json()
        assert pub_data["publish_at"] == ""
        assert pub_data["unpublish_at"] != ""
        assert pub_data["public_url"] == "/pages/hola?locale=es"

        # A restore answers with the stored schedule in the same form, UTC and saying so.
        await client.post(f"/builder/{pid}/snapshots", headers={"X-CSRF-Token": csrf})
        async with db.session(read_only=True) as session:
            snapshot = (await session.scalars(sa.select(PageSnapshot))).first()
        assert snapshot is not None
        restored = await client.post(
            f"/builder/snapshots/{snapshot.id}/restore",
            headers={"Accept": "application/json", "X-CSRF-Token": csrf},
        )
        assert restored.json()["unpublish_at"].endswith("Z")

        unpub = await client.post(
            f"/builder/{pid}/unpublish",
            json={},
            headers={"Accept": "application/json", "X-CSRF-Token": csrf},
        )
        unpub.assert_status(200)
        unpub_data = unpub.json()
        assert unpub_data["unpublish_at"] == ""
        assert unpub_data["public_url"] is None


async def test_multilocale_fallback_cache_sitemap_forms_cli_and_batches() -> None:
    """Fallback cache invalidates, sitemap emits ?locale=, and forms/CLI respect locale."""
    base = app_options(PagesPackage(can_edit=anyone, cache_ttl=300, enable_sitemap=True))
    opts = Options(
        env=base.env,
        packages=base.packages,
        users=base.users,
        migrations=base.migrations,
        locales_path=str(Path(karu_pages.__file__).parent / "locales"),
    )
    async with Browser(opts) as client, client.refresh_database():
        # Create default (en) and Spanish (es) pages with same slug via CLI, plus an en-only page
        (
            await client.command().run(
                "pages:create", "welcome", "--title", "Welcome EN", "--publish"
            )
        ).assert_success()
        (
            await client.command().run(
                "pages:create", "welcome", "--locale", "es", "--title", "Bienvenida ES", "--publish"
            )
        ).assert_success()
        (
            await client.command().run(
                "pages:create", "en-only", "--title", "English Only", "--publish"
            )
        ).assert_success()

        # Add a form block to the Spanish page
        async with db.session() as session:
            es_page = (
                await session.scalars(
                    sa.select(Page).where(Page.locale == "es", Page.slug == "welcome")
                )
            ).one()
            form_blocks = [
                {
                    "id": "blk_es_form",
                    "type": "form",
                    "props": {
                        "heading": "Contacto",
                        "submit_label": "Enviar",
                        "success_message": "Gracias!",
                        "fields": [
                            {"name": "email", "label": "Correo", "kind": "email", "required": True}
                        ],
                    },
                    "slots": {},
                }
            ]
            es_page.blocks = form_blocks
            es_page.published_blocks = form_blocks

        # Accept-Language: es falls back to default 'en' for 'en-only' and caches under 'es'
        fallback_before = await client.get("/pages/en-only", headers={"Accept-Language": "es"})
        fallback_before.assert_status(200)
        assert "English Only" in fallback_before.text

        # Unpublishing default 'en' page must invalidate fallback cache entries for 'es'
        (
            await client.command().run("pages:unpublish", "en-only", "--locale", "en")
        ).assert_success()
        (await client.get("/pages/en-only", headers={"Accept-Language": "es"})).assert_status(404)

        # Sitemap includes both 'en' and distinct '?locale=es' entries
        sitemap = await client.get("/pages/sitemap.xml")
        sitemap.assert_status(200)
        assert "/pages/welcome</loc>" in sitemap.text
        assert "/pages/welcome?locale=es</loc>" in sitemap.text

        # Spanish form renders ?locale=es action and submits to Spanish page
        es_view = await client.get("/pages/welcome?locale=es")
        es_view.assert_status(200)
        assert "/pages/_forms/blk_es_form/welcome?locale=es" in es_view.text
        sub_res = await client.post(
            "/pages/_forms/blk_es_form/welcome?locale=es",
            data={"email": "hola@example.com"},
        )
        sub_res.assert_status(303)
        assert sub_res.headers["location"].startswith("/pages/welcome?locale=es#kp-sent-")

        # CLI snapshot with --locale and batch summary deduplicating by (locale, slug)
        (await client.command().run("pages:snapshot", "welcome", "--locale", "es")).assert_success()

        batch_id, snaps = await snapshot_all_pages(note="All locales")
        assert batch_id is not None
        assert len(snaps) == 3
        summary = await summarize_batches([batch_id])
        assert len(summary) == 1
        assert summary[0]["count"] == 3
        assert "welcome" in summary[0]["slugs"]
        assert "welcome (es)" in summary[0]["slugs"]
        assert "en-only" in summary[0]["slugs"]


async def test_overflow_int64_ids_return_404_not_500() -> None:
    """Out-of-range int64 path IDs return 404 across all builder resource handlers."""
    async with (
        Browser(app_options(PagesPackage(can_edit=anyone))) as client,
        client.refresh_database(),
    ):
        await create_user(client, email="editor@example.com")
        await sign_in(client, email="editor@example.com")
        csrf = _csrf((await client.get("/builder")).text)

        (await client.get(f"/builder/{_BIG_ID}/preview")).assert_status(404)
        (await client.get(f"/builder/{_BIG_ID}/export")).assert_status(404)
        (
            await client.post(
                f"/builder/{_BIG_ID}/snapshots",
                json={"note": "x"},
                headers={"Accept": "application/json", "X-CSRF-Token": csrf},
            )
        ).assert_status(404)
        (
            await client.post(
                f"/builder/{_BIG_ID}/duplicate",
                data={"_token": csrf},
            )
        ).assert_status(404)
        (
            await client.post(
                f"/builder/snapshots/{_BIG_ID}/restore",
                json={},
                headers={"Accept": "application/json", "X-CSRF-Token": csrf},
            )
        ).assert_status(404)


async def test_scheduler_precedence_and_snapshot_pruning() -> None:
    """Later due timestamp wins when both dates are due, and snapshots are pruned."""
    async with (
        Browser(app_options(PagesPackage(can_edit=anyone, max_snapshots_per_page=2))) as client,
        client.refresh_database(),
    ):
        now = dates.now()
        async with db.session() as session:
            p = Page(
                title="Scheduled",
                slug="scheduled-win",
                status="draft",
                blocks=[],
                unpublish_at=now - timedelta(hours=2),
                publish_at=now - timedelta(hours=1),
            )
            session.add(p)
            await session.flush()
            pid = p.id
            # Pre-populate 2 snapshots so the scheduler's new snapshot triggers pruning
            session.add_all(
                [
                    PageSnapshot(
                        page_id=pid, slug="scheduled-win", title="v0", reason="manual", blocks=[]
                    ),
                    PageSnapshot(
                        page_id=pid, slug="scheduled-win", title="v1", reason="manual", blocks=[]
                    ),
                ]
            )

        report = await run_scheduled_publications()
        assert report.published == ("scheduled-win",)
        assert report.unpublished == ()

        async with db.session(read_only=True) as session:
            refreshed = await session.get(Page, pid)
        assert refreshed is not None
        assert refreshed.status == "published"
        assert refreshed.publish_at is None
        assert refreshed.unpublish_at is None

        snaps = await list_snapshots(page_id=pid, limit=20)
        assert len(snaps) == 2


def test_editor_js_typing_undo_escape_and_inline_cancel() -> None:
    """Verify editor.js typing-undo reset, Escape in inputs, and inline dblclick Escape cancel."""
    node_bin = shutil.which("node")
    if node_bin is None:
        pytest.skip("node is not installed")

    editor_js = Path(__file__).resolve().parents[1] / "src" / "karu_pages" / "assets" / "editor.js"
    safety_js = editor_js.with_name("editor_safety.js")
    script = """
    const fs = require("fs");
    const vm = require("vm");

    class FakeClassList {
      constructor() { this.set = new Set(); }
      add(...xs) { xs.forEach((x) => this.set.add(x)); }
      remove(...xs) { xs.forEach((x) => this.set.delete(x)); }
      contains(x) { return this.set.has(x); }
      toggle(x, force) {
        if (force === undefined) {
          if (this.set.has(x)) { this.set.delete(x); return false; }
          this.set.add(x); return true;
        }
        if (force) this.set.add(x); else this.set.delete(x);
        return Boolean(force);
      }
    }

    class FakeEl {
      constructor(tag = "DIV", id = "") {
        this.tagName = tag.toUpperCase();
        this.id = id;
        this.children = [];
        this.parentNode = null;
        this.dataset = {};
        this.classList = new FakeClassList();
        this.attributes = {};
        this.listeners = {};
        this.value = "";
        this.checked = false;
        this.disabled = false;
        this.contentEditable = "false";
        this._text = "";
      }
      get isContentEditable() { return this.contentEditable === "true"; }
      get textContent() { return this._text; }
      set textContent(v) { this._text = String(v); this.children = []; }
      get innerText() { return this._text; }
      set innerText(v) { this._text = String(v); }
      set innerHTML(v) { this._html = v; }
      get innerHTML() { return this._html || ""; }
      set className(v) {
        this.classList = new FakeClassList();
        String(v).split(/\\s+/).filter(Boolean).forEach((c) => this.classList.add(c));
      }
      setAttribute(k, v) { this.attributes[k] = String(v); }
      getAttribute(k) { return this.attributes[k] ?? null; }
      appendChild(ch) { ch.parentNode = this; this.children.push(ch); return ch; }
      addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
      removeEventListener(type, fn) {
        this.listeners[type] = (this.listeners[type] || []).filter((f) => f !== fn);
      }
      dispatch(type, ev = {}) {
        ev.type = type;
        ev.target = ev.target || this;
        ev.preventDefault = ev.preventDefault || (() => { ev.defaultPrevented = true; });
        ev.stopPropagation = ev.stopPropagation || (() => { ev.stopped = true; });
        for (const fn of [...(this.listeners[type] || [])]) fn(ev);
        return ev;
      }
      focus() {}
      blur() { this.dispatch("blur", {}); }
      click() { this.dispatch("click", {}); }
      closest(sel) {
        let cur = this;
        while (cur) {
          if (sel === ".kp-canvas-block" && cur.classList.contains("kp-canvas-block")) return cur;
          if (sel === "[data-action]" && cur.dataset.action) return cur;
          cur = cur.parentNode;
        }
        return null;
      }
      querySelector(sel) {
        if (sel === "h1, h2, h3") {
          return this.children.find((c) => ["H1", "H2", "H3"].includes(c.tagName)) || null;
        }
        for (const ch of this.children) {
          if (sel.includes(ch.dataset.blockId || "__none__")) return ch;
          const nested = ch.querySelector(sel);
          if (nested) return nested;
        }
        return null;
      }
      querySelectorAll() { return []; }
    }

    const byId = {};
    const makeId = (id, tag = "DIV") => {
      const el = new FakeEl(tag, id);
      byId[id] = el;
      return el;
    };

    const bootstrap = {
      page: {
        id: 1, title: "Test", slug: "test", locale: "en", description: "",
        og_image: "", canonical_url: "", noindex: false, is_homepage: false,
        status: "draft", is_published: false, has_unpublished_changes: false,
        publish_at: "", unpublish_at: "", version: 1, public_url: null,
        blocks: [{ id: "blk_1", type: "heading", props: { text: "Original" }, slots: {} }],
      },
      components: [{
        type: "heading", label: "Heading", category: "Text", icon: "heading", description: "",
        defaults: { text: "Hello" }, slots: [],
        props: [{ name: "text", label: "Text", kind: "text" }],
      }],
      icons: {},
      urls: { render: "/render", render_block: "/render-block" },
      labels: {},
    };

    const bootEl = makeId("kp-bootstrap", "SCRIPT");
    bootEl.textContent = JSON.stringify(bootstrap);
    const canvasRoot = makeId("kp-canvas-root");
    const tabBlock = makeId("kp-tab-block");
    const undoBtn = makeId("kp-undo-btn", "BUTTON");
    const redoBtn = makeId("kp-redo-btn", "BUTTON");
    const saveState = makeId("kp-save-state");
    const mediaModal = makeId("kp-media-modal");
    mediaModal.classList.add("kp-hidden");

    const blockEl = new FakeEl("DIV");
    blockEl.classList.add("kp-canvas-block");
    blockEl.dataset.blockId = "blk_1";
    blockEl.dataset.blockType = "heading";
    const h2 = new FakeEl("H2");
    h2.textContent = "Original";
    blockEl.appendChild(h2);
    canvasRoot.appendChild(blockEl);

    const docListeners = {};
    const document = {
      getElementById: (id) => byId[id] || null,
      querySelector: () => null,
      querySelectorAll: () => [],
      createElement: (tag) => new FakeEl(tag),
      createElementNS: (_ns, tag) => new FakeEl(tag),
      addEventListener: (t, fn) => { (docListeners[t] ||= []).push(fn); },
      dispatch: (t, ev) => {
        ev.preventDefault = ev.preventDefault || (() => {});
        ev.stopPropagation = ev.stopPropagation || (() => {});
        for (const fn of [...(docListeners[t] || [])]) fn(ev);
      },
    };

    const sandbox = {
      document,
      window: {
        addEventListener: () => {},
        confirm: () => true,
        localStorage: { getItem: () => null, setItem: () => {} },
      },
      CSS: { escape: (s) => s },
      fetch: async () => ({
        ok: true,
        json: async () => ({ blocks: bootstrap.page.blocks, html: "" }),
      }),
      setTimeout, clearTimeout, console,
    };
    vm.createContext(sandbox);
    for (const path of process.argv.slice(1)) {
      vm.runInContext(fs.readFileSync(path, "utf8"), sandbox);
    }

    const findInput = () =>
      tabBlock.children.flatMap((c) => c.children).find((c) => c.tagName === "INPUT");

    // 1. Select block and verify Escape inside input does NOT deselect, but Escape outside DOES.
    canvasRoot.dispatch("click", { target: blockEl });
    const propInput = findInput();
    if (!propInput) throw new Error("Inspector input missing");

    document.dispatch("keydown", { key: "Escape", target: propInput });
    if (!tabBlock.children.some((c) => c.tagName === "H3")) {
      throw new Error("Escape inside inspector input should NOT deselect block");
    }

    // 2. Typing -> Undo -> Typing again immediately must create a fresh undo step.
    propInput.value = "First edit";
    propInput.dispatch("input", {});
    if (undoBtn.disabled) throw new Error("Undo should be enabled after typing");
    undoBtn.click();
    const inputAfterUndo = findInput();
    if (inputAfterUndo.value !== "Original") throw new Error("Undo did not restore Original");
    inputAfterUndo.value = "Second edit";
    inputAfterUndo.dispatch("input", {});
    if (undoBtn.disabled) throw new Error("Typing right after Undo must arm a new undo entry");

    // 3. Inline dblclick edit cancelled with Escape reverts text and does not save.
    saveState.textContent = "Saved";
    canvasRoot.dispatch("dblclick", { target: h2 });
    h2.innerText = "Discarded text";
    h2.dispatch("keydown", { key: "Escape" });
    if (h2.textContent !== "Original") {
      throw new Error("Escape in inline edit did not revert text: " + h2.textContent);
    }
    if (saveState.textContent !== "Saved") {
      throw new Error("Escape in inline edit should not mark dirty");
    }

    // 4. Escape outside inputs DOES deselect the selected block.
    document.dispatch("keydown", { key: "Escape", target: new FakeEl("BODY") });
    if (tabBlock.children.some((c) => c.tagName === "H3")) {
      throw new Error("Escape outside input should deselect block");
    }
    console.log("EDITOR_JS_OK");
    """
    proc = subprocess.run(  # noqa: S603
        [node_bin, "-e", script, str(safety_js), str(editor_js)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"node failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "EDITOR_JS_OK" in proc.stdout
