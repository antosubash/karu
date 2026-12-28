"""End-to-end HTTP, authorization, CSRF, public serving, and CLI command tests."""

from __future__ import annotations

import json
import re
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path

from karu import Options, Routes, db
from karu.routing import Router
from karu.web import Request, Response
from karu_admin import AdminPackage, is_member
from pages_app import (
    Browser,
    User,
    app_options,
    create_user,
    extract_meta_csrf,
    sign_in,
)

from karu_pages import Page, PagesPackage, anyone, render_page


async def test_access_is_fail_closed_by_default() -> None:
    """Default PagesPackage() forbids even signed-in users until can_edit is configured."""
    async with Browser(app_options(PagesPackage())) as client, client.refresh_database():
        await create_user(client, email="ada@example.com")

        # Anonymous redirected to login.
        (await client.get("/builder")).assert_redirect("/builder/login")
        # Signed-in user gets 403 because can_edit defaults to no_one.
        await sign_in(client, email="ada@example.com")
        (await client.get("/builder")).assert_forbidden()
        (await client.get("/builder/new")).assert_forbidden()


async def test_is_member_of_the_admin_panel_works_as_can_edit() -> None:
    options = app_options(PagesPackage(can_edit=is_member))
    app = replace(options, packages=(*options.packages, AdminPackage()))
    async with Browser(app) as client, client.refresh_database():
        await create_user(client, is_editor=False)
        await sign_in(client)
        (await client.get("/builder")).assert_forbidden()

        (await client.command().run("admin:grant", "ada@example.com")).assert_success()

        (await client.get("/builder")).assert_ok()


async def test_one_network_cannot_try_account_after_account() -> None:
    async with Browser(app_options(PagesPackage())) as client, client.refresh_database():
        page = await client.get("/builder/login")
        token = re.search(r'name="_token" value="([^"]+)"', page.text)
        assert token is not None
        for number in range(21):
            tried = await client.post(
                "/builder/login",
                data={"_token": token[1], "email": f"user{number}@example.com", "password": "x"},
            )
            assert (tried.status_code == 429) is (number == 20)


async def test_signing_in_does_not_start_the_limit_of_a_network_again() -> None:
    app = app_options(PagesPackage(can_edit=anyone))
    async with Browser(app) as client, client.refresh_database():
        user = await create_user(client)
        page = await client.get("/builder/login")
        token = re.search(r'name="_token" value="([^"]+)"', page.text)
        assert token is not None
        form = {"_token": token[1], "email": "nobody@example.com", "password": "x"}
        for number in range(21):
            with client.acting_as(user) if number % 2 else nullcontext():
                tried = await client.post("/builder/login", data=form)
            assert (tried.status_code == 429) is (number == 20)


async def test_custom_can_edit_predicate_checks_user_role() -> None:
    pkg = PagesPackage(can_edit=lambda u: isinstance(u, User) and u.is_editor)
    async with Browser(app_options(pkg)) as client, client.refresh_database():
        await create_user(client, email="viewer@example.com", is_editor=False)
        await create_user(client, email="editor@example.com", is_editor=True)

        await sign_in(client, email="viewer@example.com")
        (await client.get("/builder")).assert_forbidden()

    async with Browser(app_options(pkg)) as client, client.refresh_database():
        await create_user(client, email="editor@example.com", is_editor=True)
        await sign_in(client, email="editor@example.com")
        (await client.get("/builder")).assert_ok().assert_see("Pages")


async def test_full_builder_lifecycle_save_render_preview_publish_and_delete(
    database: str,
) -> None:
    pkg = PagesPackage(can_edit=anyone)
    async with (
        Browser(app_options(pkg, DB_URL=database)) as client,
        client.refresh_database(),
    ):
        await create_user(client, email="ada@example.com")
        await sign_in(client, email="ada@example.com")

        # 1. Create a page with the 'landing' starter preset.
        new_form = await client.get("/builder/new")
        new_form.assert_ok()
        form_csrf = _extract_hidden_token(new_form.text)

        created = await client.post(
            "/builder/new",
            data={
                "_token": form_csrf,
                "title": "Spring Launch",
                "slug": "spring-launch",
                "description": "Our spring release page.",
                "preset": "landing",
            },
        )
        created.assert_status(303)
        edit_url = created.headers["location"]
        assert edit_url.endswith("/edit")
        page_id = edit_url.rstrip("/").split("/")[-2]

        # 2. Open the drag-and-drop visual studio and verify assets, CSP, and bootstrap JSON.
        studio = await client.get(edit_url)
        studio.assert_ok()
        studio.assert_see("Spring Launch")
        studio.assert_see("/spring-launch")
        studio.assert_see("editor.js")
        studio.assert_see("pages.css")
        csp = studio.headers.get("content-security-policy", "")
        assert "script-src 'self'" in csp
        assert "unsafe-inline" not in csp
        csrf = extract_meta_csrf(studio.text)

        # 3. Draft is NOT publicly visible yet, but IS visible in authenticated preview.
        (await client.get("/pages/spring-launch")).assert_not_found()
        preview = await client.get(f"/builder/{page_id}/preview")
        preview.assert_ok().assert_see("Preview mode").assert_see(
            "A headline that says what you offer"
        )

        # 4. Live-render a dragged block tree via POST /builder/render (requires CSRF!).
        no_csrf = await client.post("/builder/render", json={"blocks": []})
        no_csrf.assert_status(419)

        new_blocks = [
            {
                "id": "hero_1",
                "type": "hero",
                "props": {
                    "eyebrow": "v2.0",
                    "heading": "Dragged Hero Headline",
                    "subheading": "Edited right inside the studio.",
                    "primary_label": "Try now",
                    "primary_url": "/signup",
                    "align": "center",
                    "theme": "dark",
                },
                "slots": {},
            },
            {
                "id": "cols_1",
                "type": "columns",
                "props": {"count": "2", "gap": "md"},
                "slots": {
                    "col_1": [
                        {
                            "id": "h_left",
                            "type": "heading",
                            "props": {"text": "Left Column Heading", "level": "h3"},
                            "slots": {},
                        }
                    ],
                    "col_2": [
                        {
                            "id": "t_right",
                            "type": "text",
                            "props": {"body": "Right column paragraph."},
                            "slots": {},
                        }
                    ],
                },
            },
        ]

        rendered = await client.post(
            "/builder/render",
            json={"blocks": new_blocks},
            headers={"X-CSRF-Token": csrf, "Accept": "application/json"},
        )
        rendered.assert_ok()
        rendered_data = rendered.json()
        assert "Dragged Hero Headline" in rendered_data["html"]
        assert 'data-slot-name="col_1"' in rendered_data["html"]
        assert "Left Column Heading" in rendered_data["html"]

        # 5. Live-render a single updated block via POST /builder/render-block.
        single = await client.post(
            "/builder/render-block",
            json={"block": new_blocks[0]},
            headers={"X-CSRF-Token": csrf, "Accept": "application/json"},
        )
        single.assert_ok()
        assert "Dragged Hero Headline" in single.json()["html"]

        # 6. Reject dangerous URLs during PUT save (returns 422 JSON).
        bad_save = await client.put(
            f"/builder/{page_id}",
            json={"blocks": [{"type": "hero", "props": {"primary_url": "javascript:alert(1)"}}]},
            headers={"X-CSRF-Token": csrf, "Accept": "application/json"},
        )
        bad_save.assert_status(422)

        # 7. Save valid changes via PUT /builder/{page}.
        saved = await client.put(
            f"/builder/{page_id}",
            json={
                "title": "Spring Launch Updated",
                "slug": "spring-launch",
                "description": "Updated SEO description.",
                "blocks": new_blocks,
            },
            headers={"X-CSRF-Token": csrf, "Accept": "application/json"},
        )
        saved.assert_ok()
        assert saved.json()["title"] == "Spring Launch Updated"

        preview_resp = await client.get(f"/builder/{page_id}/preview")
        preview_resp.assert_ok()
        assert "Back to editor" in preview_resp.text
        assert f'href="/builder/{page_id}/edit"' in preview_resp.text

        # 8. Publish the page -> now live at /pages/spring-launch!
        published = await client.post(
            f"/builder/{page_id}/publish",
            json={},
            headers={"X-CSRF-Token": csrf, "Accept": "application/json"},
        )
        published.assert_ok()
        assert published.json()["is_published"] is True
        assert published.json()["public_url"] == "/pages/spring-launch"

        public_resp = await client.get("/pages/spring-launch")
        public_resp.assert_ok()
        public_resp.assert_see("Spring Launch Updated")
        public_resp.assert_see("Updated SEO description.")
        public_resp.assert_see("Dragged Hero Headline")
        public_resp.assert_see("Left Column Heading")
        public_resp.assert_see("Right column paragraph.")
        # Public page ships zero JS!
        assert "<script" not in public_resp.text

        # 9. Search and filter on dashboard index.
        (await client.get("/builder?status=published&q=spring")).assert_ok().assert_see(
            "Spring Launch Updated"
        )
        (await client.get("/builder?status=draft&q=spring")).assert_ok().assert_dont_see(
            "Spring Launch Updated"
        )

        # 10. Duplicate page creates a new draft copy with unique slug.
        dup = await client.post(
            f"/builder/{page_id}/duplicate",
            data={"_token": csrf},
        )
        dup.assert_status(303)
        dup_studio = await client.get(dup.headers["location"])
        dup_studio.assert_ok().assert_see("Spring Launch Updated (Copy)")

        # 11. Unpublish hides public page again.
        unpub = await client.post(
            f"/builder/{page_id}/unpublish",
            json={},
            headers={"X-CSRF-Token": csrf, "Accept": "application/json"},
        )
        unpub.assert_ok()
        assert unpub.json()["is_published"] is False
        (await client.get("/pages/spring-launch")).assert_not_found()

        # 12. Delete page permanently.
        deleted = await client.post(
            f"/builder/{page_id}/delete",
            json={},
            headers={"X-CSRF-Token": csrf, "Accept": "application/json"},
        )
        deleted.assert_ok()
        assert deleted.json()["deleted"] is True
        (await client.get(edit_url)).assert_not_found()


async def test_editor_bootstrap_escapes_script_closing_tags() -> None:
    pkg = PagesPackage(can_edit=anyone)
    async with Browser(app_options(pkg)) as client, client.refresh_database():
        await create_user(client, email="ada@example.com")
        await sign_in(client, email="ada@example.com")

        new_form = await client.get("/builder/new")
        csrf = _extract_hidden_token(new_form.text)
        created = await client.post(
            "/builder/new",
            data={
                "_token": csrf,
                "title": "</script><script>alert(1)</script>",
                "slug": "xss-check",
                "preset": "blank",
            },
        )
        created.assert_status(303)
        studio = await client.get(created.headers["location"])
        studio.assert_ok()
        assert "</script><script>alert(1)</script>" not in studio.text
        # Bootstrap JSON block still parses cleanly.
        marker = '<script type="application/json" id="kp-bootstrap">'
        start = studio.text.index(marker) + len(marker)
        end = studio.text.index("</script>", start)
        parsed = json.loads(studio.text[start:end])
        assert parsed["page"]["title"] == "</script><script>alert(1)</script>"


async def test_render_page_helper_works_on_custom_app_routes() -> None:
    def register_web(router: Router) -> None:
        async def landing(request: Request) -> Response:
            return await render_page(request.path_value("slug"))

        router.get("/site/{slug}", landing).name("site.show")

    base = app_options(PagesPackage(can_edit=anyone, public_path=None))
    opts = Options(
        env=base.env,
        packages=base.packages,
        users=base.users,
        migrations=base.migrations,
        routes=Routes(web=register_web),
    )
    async with Browser(opts) as client, client.refresh_database():
        (
            await client.command().run("pages:create", "welcome", "--preset", "about", "--publish")
        ).assert_success()
        (await client.get("/pages/welcome")).assert_not_found()
        (await client.get("/site/welcome")).assert_ok().assert_see("Who we are")


async def test_cli_commands_create_list_publish_and_unpublish() -> None:
    async with (
        Browser(app_options(PagesPackage(can_edit=anyone))) as client,
        client.refresh_database(),
    ):
        empty = await client.command().run("pages:list")
        empty.assert_success()
        assert "No pages yet" in empty.output

        (
            await client.command().run(
                "pages:create", "pricing", "--title", "Pricing Plans", "--preset", "landing"
            )
        ).assert_success()

        listed = await client.command().run("pages:list")
        listed.assert_success()
        assert "pricing" in listed.output
        assert "Pricing Plans" in listed.output
        (await client.get("/pages/pricing")).assert_not_found()

        (await client.command().run("pages:publish", "pricing")).assert_success()
        (await client.get("/pages/pricing")).assert_ok().assert_see("Pricing Plans")

        (await client.command().run("pages:unpublish", "pricing")).assert_success()
        (await client.get("/pages/pricing")).assert_not_found()


def _extract_hidden_token(html: str) -> str:
    marker = 'name="_token" value="'
    start = html.index(marker) + len(marker)
    return html[start : html.index('"', start)]


async def test_a_new_page_needs_only_a_title() -> None:
    """A browser sends every field of the form, so the optional ones arrive as ``""``."""
    async with (
        Browser(app_options(PagesPackage(can_edit=anyone))) as client,
        client.refresh_database(),
    ):
        await create_user(client, email="ada@example.com")
        await sign_in(client, email="ada@example.com")
        token = _extract_hidden_token((await client.get("/builder/new")).text)
        blank = dict.fromkeys(("slug", "locale", "description", "preset"), "")
        created = await client.post(
            "/builder/new", data={"_token": token, "title": "Spring Launch", **blank}
        )
        created.assert_status(303)
        assert created.headers["location"].endswith("/edit")


async def test_taking_a_page_offline_is_not_the_main_button() -> None:
    async with (
        Browser(app_options(PagesPackage(can_edit=anyone))) as client,
        client.refresh_database(),
    ):
        await create_user(client, email="ada@example.com")
        await sign_in(client, email="ada@example.com")
        token = _extract_hidden_token((await client.get("/builder/new")).text)
        created = await client.post("/builder/new", data={"_token": token, "title": "Launch"})
        editor = created.headers["location"]
        button = 'id="kp-publish-btn" class="kp-ui-btn kp-ui-btn-{} kp-ui-btn-sm"'
        assert button.format("primary") in (await client.get(editor)).text

        published = await client.post(
            editor.removesuffix("/edit") + "/publish",
            json={},
            headers={"X-CSRF-Token": token, "Accept": "application/json"},
        )
        published.assert_ok()
        assert button.format("ghost") in (await client.get(editor)).text


async def test_builder_management_views_share_consistent_navigation_and_studio_panel_toggles() -> (
    None
):
    async with (
        Browser(app_options(PagesPackage(can_edit=anyone))) as client,
        client.refresh_database(),
    ):
        await create_user(client, email="ada@example.com")
        await sign_in(client, email="ada@example.com")

        nav_paths = (
            "/builder",
            "/builder/media",
            "/builder/synced-blocks",
            "/builder/redirects",
            "/builder/submissions",
            "/builder/snapshots",
            "/builder/import",
        )
        for path in nav_paths:
            resp = await client.get(path)
            resp.assert_ok()
            assert 'class="kp-topnav"' in resp.text
            for target in nav_paths:
                assert f'href="{target}"' in resp.text
            assert 'action="/builder/logout"' in resp.text
            assert f'href="{path}" aria-current="page"' in resp.text

        # Studio editor includes desktop sidebar collapse/expand toggles.
        token = _extract_hidden_token((await client.get("/builder/new")).text)
        created = await client.post(
            "/builder/new", data={"_token": token, "title": "Layout Check", "preset": "blank"}
        )
        created.assert_status(303)
        studio = await client.get(created.headers["location"])
        studio.assert_ok()
        palette_btn = 'data-panel-toggle="palette" aria-controls="kp-palette" aria-pressed="true"'
        inspector_btn = (
            'data-panel-toggle="inspector" aria-controls="kp-inspector" aria-pressed="true"'
        )
        assert palette_btn in studio.text
        assert inspector_btn in studio.text


def test_editor_css_supports_mobile_search_wrap_and_desktop_sidebar_collapse() -> None:
    css = (Path(__file__).resolve().parents[1] / "src/karu_pages/assets/editor.css").read_text(
        encoding="utf-8"
    )
    both_hidden = '.kp-editor[data-hide-palette="true"][data-hide-inspector="true"] .kp-workspace'
    assert both_hidden in css
    assert "flex-wrap: wrap;" in css
    assert "min-width: 0;" in css


async def test_the_pages_search_reads_like_wildcards_as_text() -> None:
    async with (
        Browser(app_options(PagesPackage(can_edit=anyone))) as client,
        client.refresh_database(),
    ):
        await create_user(client, email="ada@example.com")
        await sign_in(client, email="ada@example.com")
        async with client.app.scope(), db.session() as session:
            session.add_all(
                [
                    Page(title="Save 100% today", slug="sale"),
                    Page(title="Save 100 things", slug="things"),
                ]
            )

        found = (await client.get("/builder?q=100%25")).text
        assert "Save 100% today" in found
        assert "Save 100 things" not in found
        assert "No pages match" in (await client.get("/builder?q=th_ngs")).text


async def test_a_search_without_matches_does_not_ask_for_a_first_page() -> None:
    async with (
        Browser(app_options(PagesPackage(can_edit=anyone))) as client,
        client.refresh_database(),
    ):
        await create_user(client, email="ada@example.com")
        await sign_in(client, email="ada@example.com")

        assert "No pages yet" in (await client.get("/builder")).text
        found = await client.get("/builder?q=missing")
        assert "No pages match" in found.text
        assert "Create your first page" not in found.text
        filtered = await client.get("/builder/submissions?slug=missing")
        assert "No submissions match" in filtered.text


async def test_editor_palette_header_groups_title_and_close_button() -> None:
    async with (
        Browser(app_options(PagesPackage(can_edit=anyone))) as client,
        client.refresh_database(),
    ):
        await create_user(client, email="ada@example.com")
        await sign_in(client, email="ada@example.com")
        token = _extract_hidden_token((await client.get("/builder/new")).text)
        res = await client.post(
            "/builder/new",
            data={"_token": token, "title": "Landing", "slug": "landing", "preset": "blank"},
        )
        editor = (await client.get(res.headers["location"])).assert_ok()
        editor.assert_see('<div class="kp-panel-head-row">')
