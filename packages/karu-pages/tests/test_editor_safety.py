"""The editor never loses work: refused values, a session that ended, and synced sections."""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest
from karu import Routes, db, jsonlib
from karu.routing import Router
from karu.web import Request, Response, json_response
from karu_admin import AdminPackage
from karu_admin import anyone as any_admin
from pages_app import Browser, app_options, create_user, extract_meta_csrf, sign_in

from karu_pages import Component, PagesPackage, Prop, SyncedBlock, anyone, validate_blocks
from karu_pages.blocks import BlockValidationError
from karu_pages.components import ComponentRegistry

STARS = Component(
    type="testimonial",
    label="Testimonial",
    props=(
        Prop("stars", "Stars", kind="number", default=4, min_value=1, max_value=5),
        Prop(
            "links",
            "Links",
            kind="items",
            item_fields=(Prop("label", "Label"), Prop("url", "URL", kind="url")),
        ),
    ),
    render=lambda ctx: f"stars {ctx.props['stars']}",
)
REFUSED = {
    "id": "one",
    "type": "testimonial",
    "props": {"stars": 99, "links": [{"label": "Kept", "url": "javascript:alert(1)"}]},
}


def test_refused_values_are_named_and_the_rest_of_the_tree_is_kept() -> None:
    registry = ComponentRegistry((STARS,))
    with pytest.raises(BlockValidationError) as refused:
        validate_blocks([REFUSED], registry)
    assert (refused.value.block_id, refused.value.prop) == ("one", "stars")

    issues: list[BlockValidationError] = []
    blocks = validate_blocks(
        [REFUSED, {"id": "two", "type": "testimonial"}], registry, issues=issues
    )
    assert [issue.prop for issue in issues] == ["stars", "links.0.url"]
    assert blocks[0]["props"] == {"stars": 4, "links": [{"label": "Kept", "url": ""}]}
    assert blocks[1]["id"] == "two"


async def test_canvas_draws_every_block_while_one_value_is_refused() -> None:
    package = PagesPackage(can_edit=anyone, components=(STARS,))
    async with Browser(app_options(package)) as client, client.refresh_database():
        await create_user(client)
        await sign_in(client)
        token = {"X-CSRF-Token": await _token(client)}
        tree = [REFUSED, {"id": "two", "type": "heading", "props": {"text": "Added later"}}]

        drawn = await client.post("/builder/render", json={"blocks": tree}, headers=token)
        drawn.assert_ok()
        payload = drawn.json()
        assert "Added later" in payload["html"]
        assert payload["errors"][0]["block_id"] == "one"
        assert 'tabindex="0"' in payload["html"]
        assert 'aria-label="Delete: Testimonial"' in payload["html"]

        single = await client.post("/builder/render-block", json={"block": REFUSED}, headers=token)
        single.assert_ok()
        assert [error["prop"] for error in single.json()["errors"]] == ["stars", "links.0.url"]


async def test_token_is_only_given_to_a_signed_in_editor() -> None:
    options = app_options(PagesPackage(can_edit=anyone))
    async with Browser(options) as client, client.refresh_database():
        refused = await client.get("/builder/session", headers={"accept": "application/json"})
        refused.assert_status(401)
        await create_user(client)
        await sign_in(client)
        given = await client.get("/builder/session", headers={"accept": "application/json"})
        given.assert_ok()
        assert given.json()["csrf_token"] == await _token(client)


async def test_synced_section_opens_with_its_values_and_refuses_a_stale_save() -> None:
    package = PagesPackage(can_edit=anyone, components=(STARS,))
    async with Browser(app_options(package)) as client, client.refresh_database():
        await create_user(client)
        await sign_in(client)
        async with client.app.scope(), db.session() as session:
            section = SyncedBlock(
                name="Announcement", slug="announcement", description="Top bar", blocks=[]
            )
            session.add(section)
            await session.flush()

        editor = await client.get(f"/builder/synced-blocks/{section.id}/edit")
        editor.assert_ok()
        for stored in ('value="Announcement"', 'value="announcement"', ">Top bar</textarea>"):
            assert stored in editor.text
        assert "blocks_json" not in editor.text

        url = f"/builder/synced-blocks/{section.id}"
        token = {"X-CSRF-Token": extract_meta_csrf(editor.text)}
        version = _bootstrap(editor.text)["page"]["version"]
        change = {"title": "Announcement", "slug": "announcement", "blocks": [], "version": version}

        refused = await client.put(url, json={**change, "blocks": [REFUSED]}, headers=token)
        refused.assert_status(422)
        assert (refused.json()["block_id"], refused.json()["prop"]) == ("one", "stars")

        first = await client.put(url, json={**change, "description": "New"}, headers=token)
        first.assert_ok()
        stale = await client.put(url, json={**change, "description": "Old tab"}, headers=token)
        stale.assert_status(409)


def test_requests_are_sent_again_after_signing_in_and_drafts_survive() -> None:
    node_bin = shutil.which("node")
    if node_bin is None:
        pytest.skip("node is not installed")
    assets = Path(__file__).resolve().parents[1] / "src" / "karu_pages" / "assets"
    script = """
    const fs = require("fs");
    const vm = require("vm");
    const assert = require("assert");
    const store = new Map();
    const sent = [];
    let signedIn = false;
    const hidden = { value: "old" };
    const sandbox = {
      document: {
        querySelector: () => ({ getAttribute: () => "old" }),
        querySelectorAll: () => [hidden],
      },
      window: {
        localStorage: {
          getItem: (k) => store.get(k) ?? null,
          setItem: (k, v) => store.set(k, v),
          removeItem: (k) => store.delete(k),
        },
      },
      fetch: async (url, options = {}) => {
        if (url === "/session") {
          if (!signedIn) return { ok: false, status: 401 };
          return { ok: true, status: 200, json: async () => ({ csrf_token: "new" }) };
        }
        sent.push(options.headers["X-CSRF-Token"]);
        const ok = options.headers["X-CSRF-Token"] === "new";
        return { ok, status: ok ? 200 : 419 };
      },
      setTimeout, clearTimeout, console,
    };
    vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), sandbox);
    const safety = sandbox.window.KaruEditorSafety;
    (async () => {
      let asked = 0;
      const server = safety.connect({
        sessionUrl: "/session", labels: {}, onSignedOut: () => { asked += 1; },
      });
      await assert.rejects(server.send("/save", { method: "PUT" }), (err) => err.signedOut);
      assert.strictEqual(asked, 1);
      signedIn = true;
      assert.strictEqual((await server.send("/save", { method: "PUT" })).status, 200);
      assert.deepStrictEqual(sent, ["old", "old", "new"]);
      assert.strictEqual(hidden.value, "new");

      const draft = safety.draft("k", () => ({ version: 1, page: { title: "T" }, blocks: [] }));
      draft.schedule();
      draft.flush();
      assert.strictEqual(draft.read().page.title, "T");
      draft.clear();
      assert.strictEqual(draft.read(), null);
      console.log("SAFETY_OK");
    })();
    """
    proc = subprocess.run(  # noqa: S603
        [node_bin, "-e", script, str(assets / "editor_safety.js")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert "SAFETY_OK" in proc.stdout, proc.stderr


async def _token(client: Browser) -> str:
    """Read the session's token from a builder form (a new page editor would need a page)."""
    html = (await client.get("/builder/synced-blocks/new")).text
    marker = 'name="_token" value="'
    start = html.index(marker) + len(marker)
    return html[start : html.index('"', start)]


def _bootstrap(html: str) -> dict:
    start = html.index('id="kp-bootstrap">') + len('id="kp-bootstrap">')
    return jsonlib.loads(html[start : html.index("</script>", start)])


async def test_builder_and_admin_panel_link_each_other_and_share_their_sign_in() -> None:
    alone = app_options(PagesPackage(can_edit=anyone))
    async with Browser(alone) as client, client.refresh_database():
        await create_user(client)
        await sign_in(client)
        (await client.get("/builder")).assert_ok().assert_dont_see('href="/admin"')

    panel = AdminPackage(can_enter=any_admin)
    both = app_options(PagesPackage(can_edit=anyone))
    both = replace(both, packages=(*both.packages, panel))
    async with Browser(both) as client, client.refresh_database():
        await create_user(client)
        await sign_in(client)
        (await client.get("/builder")).assert_ok().assert_see('href="/admin"')
        (await client.get("/admin")).assert_ok().assert_see('href="/builder"')


async def test_the_panel_links_no_builder_for_the_apps_own_pages() -> None:
    def routes(router: Router) -> None:
        router.get("/pages", _nothing).name("pages.index")

    options = replace(app_options(), packages=(AdminPackage(can_enter=any_admin),))
    async with (
        Browser(replace(options, routes=Routes(web=routes))) as client,
        client.refresh_database(),
    ):
        client.acting_as(await create_user(client))
        (await client.get("/admin")).assert_ok().assert_dont_see('href="/pages"')


async def test_builder_ignores_an_app_route_that_needs_parameters() -> None:
    def routes(router: Router) -> None:
        router.get("/teams/{team}/admin", _nothing).name("admin.dashboard")

    options = app_options(PagesPackage(can_edit=anyone))
    async with (
        Browser(replace(options, routes=Routes(web=routes))) as client,
        client.refresh_database(),
    ):
        await create_user(client)
        await sign_in(client)
        (await client.get("/builder")).assert_ok().assert_dont_see("/teams/")


async def _nothing(request: Request) -> Response:
    return json_response({})
