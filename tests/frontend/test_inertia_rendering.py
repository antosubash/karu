"""How pages, error pages and head tags reach Inertia's client."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest

from karu import inertia
from karu.app import App
from karu.config.env import read_testing_env
from karu.crypt import generate_key
from karu.head import Head
from karu.inertia import InertiaMiddleware, SSRClient
from karu.options import Options, Routes
from karu.pagination import Paginator, SimplePaginator
from karu.routing import Router
from karu.session import MemorySessionStore, StartSession
from karu.testing import TestClient
from karu.web import Request, Response, abort, redirect
from karu.web.errors import Errors

_ROOT_VIEW = "<head>{{ inertia_head }}</head><body>{{ inertia_body }}</body>"


def _app(tmp_path: Path, routes: Any, **options: Any) -> App:
    views = tmp_path / "resources" / "views"
    views.mkdir(parents=True)
    (views / "app.html").write_text(_ROOT_VIEW, encoding="utf-8")

    def web(router: Router) -> None:
        router.middleware(StartSession(), InertiaMiddleware(render_errors=True)).group(routes)

    env = read_testing_env(
        {"APP_KEY": generate_key(), "SESSION_SECURE_COOKIE": "false"}, root=tmp_path
    )
    return App(
        Options(
            env=env,
            routes=Routes(web=web),
            session_store=MemorySessionStore(),
            inertia_version="v1",
            **options,
        )
    )


def _page_app(tmp_path: Path, props: dict[str, Any], **options: Any) -> App:
    """An app with one page, ``/``."""

    async def show(request: Request) -> Response:
        return await inertia.render("Show", props, request=request)

    return _app(tmp_path, lambda router: router.get("/", show), **options)


async def _visit(client: TestClient, url: str = "/", **headers: str) -> dict[str, Any]:
    names = {name.replace("_", "-"): value for name, value in headers.items()}
    resp = await client.get(url, headers={"X-Inertia": "true", "X-Inertia-Version": "v1"} | names)
    return resp.assert_ok().assert_inertia().page


def _partial(*, only: str = "", exclude: str = "") -> dict[str, str]:
    headers = {"X_Inertia_Partial_Component": "Show"}
    if only:
        headers["X_Inertia_Partial_Data"] = only
    if exclude:
        headers["X_Inertia_Partial_Except"] = exclude
    return headers


# -- props ---------------------------------------------------------------------------------


async def test_a_dotted_path_asks_for_the_prop_that_holds_it(tmp_path: Path) -> None:
    app = _page_app(tmp_path, {"auth": inertia.optional(lambda: {"notes": [1]}), "other": 1})
    async with TestClient(app) as client:
        props = (await _visit(client, **_partial(only="auth.notes")))["props"]
    assert props["auth"] == {"notes": [1]}
    assert "other" not in props


async def test_a_partial_reload_can_exclude_part_of_a_prop(tmp_path: Path) -> None:
    auth = {"user": {"name": "Ada", "notes": [1]}, "teams": [2]}
    async with TestClient(_page_app(tmp_path, {"auth": auth})) as client:
        page = await _visit(client, **_partial(exclude="auth.user.notes,auth.missing.path"))
    assert page["props"]["auth"] == {"user": {"name": "Ada"}, "teams": [2]}


async def test_reloading_part_of_a_list_prop_does_not_repeat_its_items(tmp_path: Path) -> None:
    pages = Paginator(items=[1, 2], total=2, per_page=2, current_page=1)
    props = {"feed": inertia.scroll(pages), "log": inertia.merge({"rows": [1]})}
    async with TestClient(_page_app(tmp_path, props)) as client:
        nested = await _visit(client, **_partial(only="feed.meta,log.rows"))
        whole = await _visit(client, **_partial(only="feed,log"))
    assert "mergeProps" not in nested
    assert whole["mergeProps"] == ["feed.data", "log"]


async def test_a_partial_reload_with_only_exclusions_gets_all_other_props(tmp_path: Path) -> None:
    props = {"slow": inertia.defer(lambda: "ready"), "plain": 1, "skipped": 2}
    async with TestClient(_page_app(tmp_path, props)) as client:
        page = await _visit(client, **_partial(exclude="skipped"))
    assert page["props"]["slow"] == "ready"
    assert page["props"]["plain"] == 1
    assert "skipped" not in page["props"]
    assert "deferredProps" not in page


@pytest.mark.parametrize("paginator", [Paginator, SimplePaginator])
async def test_scroll_accepts_offset_paginators(tmp_path: Path, paginator: Any) -> None:
    extra = {"total": 6} if paginator is Paginator else {"has_more": True}
    page_two = paginator(items=[3, 4], per_page=2, current_page=2, **extra)
    async with TestClient(_page_app(tmp_path, {"rows": inertia.scroll(page_two)})) as client:
        page = await _visit(client)
    assert page["props"]["rows"] == {"data": [3, 4]}
    assert page["scrollProps"]["rows"] == {
        "pageName": "page",
        "previousPage": 1,
        "nextPage": 3,
        "currentPage": 2,
        "reset": False,
    }


async def test_scroll_rejects_values_without_pages(tmp_path: Path) -> None:
    async with TestClient(_page_app(tmp_path, {"rows": inertia.scroll([1, 2])})) as client:
        resp = await client.get("/")
    resp.assert_status(500)
    assert "is a list, which has no pages" in resp.text


def test_big_integers_inside_objects_become_strings() -> None:
    @dataclass
    class Row:
        id: int

    data = {"row": Row(2**60), "rows": (Row(7), True), "ids": {2**60}}
    assert inertia.preserve_big_integers(data) == {
        "row": {"id": str(2**60)},
        "rows": [{"id": 7}, True],
        "ids": [str(2**60)],
    }


async def test_page_url_stays_encoded(tmp_path: Path) -> None:
    async def show(request: Request) -> Response:
        return await inertia.render("Show", {}, request=request)

    app = _app(tmp_path, lambda router: router.get("/tags/{name}", show))
    async with TestClient(app) as client:
        page = await _visit(client, "/tags/caf%C3%A9%3F?q=a%20b")
        doubled = await _visit(client, "http://localhost//tags/a")
    assert page["url"] == "/tags/caf%C3%A9%3F?q=a%20b"
    assert doubled["url"] == "/tags/a"  # "//tags/a" would name another host


async def test_a_flash_is_shown_on_one_page_only(tmp_path: Path) -> None:
    async def show(request: Request) -> Response:
        inertia.flash("status", "Saved.", request=request)
        return await inertia.render("Show", {}, request=request)

    async def after(request: Request) -> Response:
        return await inertia.render("After", {}, request=request)

    def routes(router: Router) -> None:
        router.get("/", show)
        router.get("/after", after)

    async with TestClient(_app(tmp_path, routes)) as client:
        assert (await _visit(client))["flash"] == {"status": "Saved."}
        assert "flash" not in await _visit(client, "/after")


# -- asset versions and errors -------------------------------------------------------------


async def test_the_version_conflict_tells_the_client_the_new_version(tmp_path: Path) -> None:
    async with TestClient(_page_app(tmp_path, {})) as client:
        resp = await client.get("/", headers={"X-Inertia": "true", "X-Inertia-Version": "old"})
    resp.assert_status(409)
    assert resp.headers["X-Karu-Reason"] == "inertia-version-mismatch"
    assert resp.headers["X-Inertia-Version"] == "v1"


@pytest.mark.parametrize("path", ["/x/%E0%AE%95", "/x/a%3Fb?q=%E0%AE%95"])
async def test_the_version_conflict_reloads_the_same_encoded_url(tmp_path: Path, path: str) -> None:
    app = _app(tmp_path, lambda router: router.get("/x/{name}", lambda _request: Response()))
    async with TestClient(app) as client:
        resp = await client.get(path, headers={"X-Inertia": "true", "X-Inertia-Version": "old"})
    assert resp.assert_status(409).headers["X-Inertia-Location"] == f"http://localhost{path}"


def test_locations_are_percent_encoded() -> None:
    assert inertia.location("/க").headers["location"] == "/%E0%AE%95"
    assert inertia.validate_inertia_location("/a%20b?q=க") == "/a%20b?q=%E0%AE%95"


async def test_server_errors_are_reported_and_shown_on_the_error_page(tmp_path: Path) -> None:
    reported: list[BaseException] = []

    async def fail(_request: Request) -> Response:
        abort(503, "Down for a minute.")

    app = _app(
        tmp_path,
        lambda router: router.get("/", fail),
        errors=Errors(report=lambda exc, _request: reported.append(exc)),
    )
    async with TestClient(app) as client:
        resp = await client.get("/", headers={"Accept": "text/html"})
    resp.assert_status(503).assert_inertia("Error").where("message", "Down for a minute.")
    assert len(reported) == 1


async def test_the_apps_own_error_renderer_comes_before_the_error_page(tmp_path: Path) -> None:
    async def missing(_request: Request) -> Response:
        abort(404)

    def render(_request: Request, _exc: BaseException) -> Response:
        return Response(status=404, body=b"ours")

    app = _app(tmp_path, lambda router: router.get("/", missing), errors=Errors(render=render))
    async with TestClient(app) as client:
        resp = await client.get("/", headers={"Accept": "text/html"})
    assert resp.text == "ours"


# -- head tags -----------------------------------------------------------------------------


async def test_head_tags_reach_the_client_on_every_visit(tmp_path: Path) -> None:
    async def show(request: Request) -> Response:
        head = Head().title("Notes").description("All <notes>")
        return await inertia.render("Show", {}, request=request, head=head)

    async with TestClient(_app(tmp_path, lambda router: router.get("/", show))) as client:
        tags = (await _visit(client))["props"]["head"]
        partial = await _visit(client, **_partial(only="other"))
        html = (await client.get("/")).text
    assert partial["props"]["head"] == tags
    assert tags[0] == '<title data-inertia="server-head-0">Notes</title>'
    assert any("All &lt;notes&gt;" in tag for tag in tags)
    for index, tag in enumerate(tags):
        assert f' data-inertia="server-head-{index}"' in tag
        assert tag in html


@pytest.mark.parametrize("shared", [False, True])
async def test_the_head_prop_is_reserved(tmp_path: Path, shared: bool) -> None:
    app = _page_app(tmp_path, {} if shared else {"head": ["<script>"]})
    async with TestClient(app) as client:
        if shared:
            app.inertia.share("head", "mine")
        resp = await client.get("/")
    resp.assert_status(500)
    assert "is reserved for the page's head tags" in resp.text


async def test_ssr_does_not_repeat_the_head_and_reuses_its_connections(tmp_path: Path) -> None:
    class Transport(httpx.AsyncBaseTransport):
        closed = 0

        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "head": [
                        '<title data-inertia="server-head-0">Ours - Shop</title>',
                        '<meta name="extra" data-inertia="extra">',
                    ],
                    "body": "<p>hi</p>",
                },
            )

        async def aclose(self) -> None:
            self.closed += 1

    async def show(request: Request) -> Response:
        return await inertia.render("Show", {}, request=request, head=Head().title("Ours"))

    transport = Transport()
    ssr = SSRClient("http://ssr.test/render", transport=transport)
    app = _app(tmp_path, lambda router: router.get("/", show), inertia_ssr=ssr)
    async with TestClient(app) as client:
        for _ in range(2):
            html = (await client.get("/")).assert_ok().text
            assert html.count("<title") == 1
            assert "Ours - Shop</title>" in html  # with the app's own title format
            assert html.count("server-head-0") >= 1
            assert '<meta name="extra"' in html
        assert transport.closed == 0
    assert transport.closed == 1


async def test_an_undecodable_ssr_response_falls_back_to_the_client() -> None:
    def garbled(_request: httpx.Request) -> httpx.Response:
        stream = httpx.ByteStream(b"not gzip")
        return httpx.Response(200, headers={"Content-Encoding": "gzip"}, stream=stream)

    ssr = SSRClient("http://ssr.test/render", transport=httpx.MockTransport(garbled))
    assert await ssr.render({"component": "Show"}) is None
    await ssr.close()


async def test_test_apps_find_their_views_under_base_path(tmp_path: Path) -> None:
    views = tmp_path / "resources" / "views"
    views.mkdir(parents=True)
    (views / "home.html").write_text("found", encoding="utf-8")
    async with TestClient(Options(base_path=tmp_path), env={"APP_NAME": "x"}) as client:
        assert client.app.views.render("home") == "found"


@pytest.mark.parametrize("hook_result", ["redirect", "abort", "crash", "raise"])
async def test_error_hooks_can_redirect_or_answer_with_another_error(
    tmp_path: Path, hook_result: str
) -> None:
    async def forbidden(_request: Request) -> Response:
        abort(403)

    def render(_request: Request, exc: BaseException) -> Response:
        if hook_result == "abort":
            abort(404, "Nothing here.")
        if hook_result == "crash":
            raise RuntimeError("broken hook")
        if hook_result == "raise":
            raise exc
        return redirect("/login")

    app = _app(
        tmp_path, lambda router: router.delete("/x", forbidden), errors=Errors(render=render)
    )
    async with TestClient(app) as client:
        resp = await client.delete("/x", headers={"X-Inertia": "true"}, follow_redirects=False)
    if hook_result == "redirect":
        resp.assert_status(303)  # a 302 would make the browser send DELETE /login
    elif hook_result in ("crash", "raise"):
        resp.assert_status(403).assert_inertia("Error")
    else:
        resp.assert_status(404).assert_inertia("Error").where("message", "Nothing here.")


def test_an_ssr_client_opens_new_connections_in_another_event_loop() -> None:
    def answer(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"head": [], "body": "<p>hi</p>"})

    ssr = SSRClient("http://ssr.test/render", transport=httpx.MockTransport(answer))

    async def visit() -> list[object]:
        used = []
        for _ in range(2):
            assert await ssr.render({"component": "Show"}) is not None
            used.append(ssr._http)
        await ssr.close()
        return used

    first, second = asyncio.run(visit()), asyncio.run(visit())
    assert first[0] is first[1]
    assert second[0] is second[1]
    assert first[0] is not second[0]
