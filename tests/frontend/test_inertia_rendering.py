"""How pages, error pages and head tags reach Inertia's client."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx2
import pytest

from karu import inertia
from karu._internal.errors import ForbiddenError, NotFoundError, model_not_found
from karu.app import App
from karu.config.env import read_testing_env
from karu.crypt import generate_key
from karu.db.errors import ForeignKeyViolationError, UniqueViolationError
from karu.head import Head
from karu.inertia import InertiaMiddleware, SSRClient
from karu.options import Options, Routes
from karu.pagination import Paginator, SimplePaginator
from karu.routing import Router
from karu.session import MemorySessionStore, StartSession
from karu.testing import TestClient
from karu.web import Request, Response, abort, redirect
from karu.web.errors import Errors, HttpError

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


async def test_a_dotted_path_asks_for_that_part_of_the_prop(tmp_path: Path) -> None:
    app = _page_app(
        tmp_path, {"auth": inertia.optional(lambda: {"notes": [1], "user": 2, "x": 3}), "other": 1}
    )
    async with TestClient(app) as client:
        props = (await _visit(client, **_partial(only="auth.user,auth.notes")))["props"]
    assert list(props["auth"].items()) == [("notes", [1]), ("user", 2)]  # in the app's order
    assert "other" not in props


async def test_a_partial_reload_can_exclude_part_of_a_prop(tmp_path: Path) -> None:
    auth = {"user": {"name": "Ada", "notes": [1]}, "teams": [2]}
    async with TestClient(_page_app(tmp_path, {"auth": auth})) as client:
        page = await _visit(client, **_partial(exclude="auth.user.notes,auth.missing.path"))
    assert page["props"]["auth"] == {"user": {"name": "Ada"}, "teams": [2]}


async def test_reloading_part_of_a_list_prop_does_not_repeat_its_items(tmp_path: Path) -> None:
    pages = Paginator(items=[1, 2], total=2, per_page=2, current_page=1)
    props = {"feed": inertia.scroll(pages), "log": inertia.merge({"rows": [1], "total": 9})}
    async with TestClient(_page_app(tmp_path, props)) as client:
        nested = await _visit(client, **_partial(only="feed.meta,log.total"))
        whole = await _visit(client, **_partial(only="feed,log"))
    assert "mergeProps" not in nested
    # Sending "rows" too would replace the rows that the page has collected so far.
    assert nested["props"]["log"] == {"total": 9}
    assert "feed" not in nested["props"]
    assert "scrollProps" not in nested  # it would move the page back to the first items
    assert whole["mergeProps"] == ["feed.data", "log"]


async def test_exclusions_win_over_requested_paths(tmp_path: Path) -> None:
    auth = inertia.optional(lambda: {"notes": {"x": 1, "y": 2}, "user": 3})
    async with TestClient(_page_app(tmp_path, {"auth": auth, "other": 1})) as client:
        parent = await _visit(client, **_partial(only="auth.notes.x", exclude="auth.notes"))
        child = await _visit(client, **_partial(only="auth.notes", exclude="auth.notes.x"))
        holder = await _visit(client, **_partial(only="auth.notes", exclude="auth"))
    for page in (parent, holder):  # not {} for auth, and not every prop
        assert not {"auth", "other"} & page["props"].keys()
    assert child["props"]["auth"] == {"notes": {"y": 2}}


async def test_an_endlessly_deep_path_finds_nothing(tmp_path: Path) -> None:
    async with TestClient(_page_app(tmp_path, {"a": {"b": 1}, "other": 1})) as client:
        page = await _visit(client, **_partial(only="a" + ".a" * 32, exclude="other" + ".a" * 32))
    assert not {"a", "other"} & page["props"].keys()


async def test_a_path_into_a_list_does_not_replace_the_list(tmp_path: Path) -> None:
    props = {"log": inertia.merge([1, 2]), "box": inertia.merge({"rows": [1]}), "user": None}
    only = "log.0,box.rows.0,user.name"
    async with TestClient(_page_app(tmp_path, props)) as client:
        sent = (await _visit(client, **_partial(only=only, exclude="log.1")))["props"]
    assert "log" not in sent
    assert "box" not in sent  # a page that hasn't loaded it would take {} for the value
    assert sent["user"] is None


@pytest.mark.parametrize("deep", [False, True])
async def test_resetting_a_path_sends_the_whole_prop_to_replace(tmp_path: Path, deep: bool) -> None:
    log = inertia.merge({"rows": [1], "total": 9}, deep=deep)
    async with TestClient(_page_app(tmp_path, {"log": log})) as client:
        page = await _visit(client, **_partial(only="other,log.rows"), X_Inertia_Reset="log.rows")
    assert page["props"]["log"] == {"rows": [1], "total": 9}
    assert not {"mergeProps", "deepMergeProps"} & page.keys()


async def test_scroll_items_and_position_travel_together(tmp_path: Path) -> None:
    pages = Paginator(items=[1, 2], total=2, per_page=2, current_page=1)
    async with TestClient(_page_app(tmp_path, {"feed": inertia.scroll(pages)})) as client:
        without = await _visit(client, **_partial(exclude="feed.data"))
        items = await _visit(client, **_partial(only="feed.data"))
        reset = await _visit(client, **_partial(only="feed.data"), X_Inertia_Reset="feed.data")
    assert "feed" not in without["props"]
    assert not {"scrollProps", "mergeProps"} & without.keys()
    assert items["props"]["feed"] == {"data": [1, 2]}
    assert items["mergeProps"] == ["feed.data"]
    assert items["scrollProps"]["feed"]["currentPage"] == 1
    assert "mergeProps" not in reset
    assert reset["scrollProps"]["feed"]["reset"] is True


async def test_a_once_prop_is_always_sent_whole(tmp_path: Path) -> None:
    value = {"theme": "dark", "plan": "pro"}
    settings = inertia.once(lambda: value, key="settings:1", expires=60)
    # The client lists every key it was sent, but holds only the last value, here another team's.
    held = {"X_Inertia_Except_Once_Props": "settings:1,settings:2"}
    async with TestClient(_page_app(tmp_path, {"settings": settings})) as client:
        page = await _visit(client, **_partial(only="settings.theme"), **held)
    assert page["props"]["settings"] == value
    assert "expiresAt" in page["onceProps"]["settings:1"]


async def test_an_always_prop_is_always_sent_whole(tmp_path: Path) -> None:
    auth = {"notes": 1, "permissions": [2]}
    async with TestClient(_page_app(tmp_path, {"auth": inertia.always(auth)})) as client:
        for paths in (_partial(only="auth.notes"), _partial(exclude="auth.permissions")):
            assert (await _visit(client, **paths))["props"]["auth"] == auth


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


async def test_ssr_does_not_repeat_the_head(tmp_path: Path) -> None:
    title = '<title data-inertia="server-head-0">Ours - Shop</title>'  # in the app's own format
    extra = '<meta name="extra" data-inertia="extra">'

    def answer(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"head": [title, extra], "body": "<p>hi</p>"})

    async def show(request: Request) -> Response:
        return await inertia.render("Show", {}, request=request, head=Head().title("Ours"))

    ssr = SSRClient("http://ssr.test/render", transport=httpx2.MockTransport(answer))
    app = _app(tmp_path, lambda router: router.get("/", show), inertia_ssr=ssr)
    async with TestClient(app) as client:
        html = (await client.get("/")).assert_ok().text
    assert html.count("<title") == 1
    assert title in html
    assert extra in html


async def test_an_undecodable_ssr_response_falls_back_to_the_client() -> None:
    def garbled(_request: httpx2.Request) -> httpx2.Response:
        stream = httpx2.ByteStream(b"not gzip")
        return httpx2.Response(200, headers={"Content-Encoding": "gzip"}, stream=stream)

    ssr = SSRClient("http://ssr.test/render", transport=httpx2.MockTransport(garbled))
    assert await ssr.render({"component": "Show"}) is None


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


async def test_inertia_csrf_mismatch_redirects_back_with_error_and_flash(tmp_path: Path) -> None:
    from karu.session import ValidateCSRFToken

    async def form_page(request: Request) -> Response:
        return await inertia.render("Form", {}, request=request)

    async def save(request: Request) -> Response:
        return redirect("/form", status=303)

    def routes(r: Router) -> None:
        r.middleware(ValidateCSRFToken()).group(
            lambda g: (g.get("/form", form_page), g.post("/form", save))
        )

    app = _app(tmp_path, routes)
    async with TestClient(app) as client:
        # Without any prior page or Referer, Inertia 419 still falls back to the Error page.
        no_origin = await client.post(
            "/form",
            headers={"X-Inertia": "true", "X-Inertia-Version": "v1"},
            json={"title": "Draft"},
        )
        no_origin.assert_status(419).assert_header("X-CSRF-Error", "token-mismatch")
        no_origin.assert_inertia("Error").where("status", 419)

        # After loading the form, an expired/wrong CSRF token redirects 303 back to the form.
        await client.get("/form", headers={"X-Inertia": "true", "X-Inertia-Version": "v1"})
        expired = await client.post(
            "/form",
            headers={
                "X-Inertia": "true",
                "X-Inertia-Version": "v1",
                "X-XSRF-TOKEN": "stale-token",
                "X-Inertia-Error-Bag": "noteForm",
                "Referer": "http://localhost/form",
            },
            json={"title": "Keep me"},
            follow_redirects=False,
        )
        expired.assert_status(303).assert_header("X-CSRF-Error", "token-mismatch")
        assert expired.headers["location"] == "http://localhost/form"
        fresh_token = client.cookies["XSRF-TOKEN"]
        assert fresh_token and fresh_token != "stale-token"

        reloaded = await client.get(
            "/form",
            headers={"X-Inertia": "true", "X-Inertia-Version": "v1"},
        )
        page = reloaded.assert_ok().assert_inertia("Form")
        page.flash("error", "This page expired. Please try again.")
        assert page.props["errors"] == {
            "noteForm": {"_csrf": ["This page expired. Please try again."]}
        }

        # Resubmitting with the refreshed XSRF-TOKEN cookie succeeds immediately.
        retried = await client.post(
            "/form",
            headers={
                "X-Inertia": "true",
                "X-Inertia-Version": "v1",
                "X-XSRF-TOKEN": fresh_token,
                "Referer": "http://localhost/form",
            },
            json={"title": "Keep me"},
            follow_redirects=False,
        )
        retried.assert_status(303)
        assert "x-csrf-error" not in retried.headers

        # Non-Inertia HTML requests still receive the 419 Error page.
        plain_html = await client.post(
            "/form",
            headers={"Accept": "text/html", "Referer": "http://localhost/form"},
        )
        plain_html.assert_status(419).assert_inertia("Error").where("status", 419)


@pytest.mark.parametrize(
    ("raised", "message"),
    [
        (ForeignKeyViolationError("FOREIGN KEY constraint failed"), "Other records still need"),
        (UniqueViolationError("UNIQUE constraint failed"), "This clashes with what is already"),
        (HttpError("It has bookings.", status_code=409), "It has bookings."),
    ],
)
async def test_inertia_conflict_goes_back_to_the_page_with_a_message(
    tmp_path: Path, raised: Exception, message: str
) -> None:
    async def form_page(request: Request) -> Response:
        return await inertia.render("Form", {}, request=request)

    async def remove(request: Request) -> Response:
        raise raised

    def routes(r: Router) -> None:
        r.get("/form", form_page)
        r.delete("/form", remove)

    app = _app(tmp_path, routes)
    visit = {"X-Inertia": "true", "X-Inertia-Version": "v1"}
    async with TestClient(app) as client:
        await client.get("/form", headers=visit)
        refused = await client.delete(
            "/form", headers={**visit, "Referer": "http://localhost/form"}, follow_redirects=False
        )
        refused.assert_status(303)
        assert refused.headers["location"] == "http://localhost/form"

        page = (await client.get("/form", headers=visit)).assert_ok().assert_inertia("Form")
        [said] = page.props["errors"]["_conflict"]
        assert said.startswith(message)
        assert "constraint" not in said
        page.flash("error", said)


@pytest.mark.parametrize(
    "raised",
    [ForbiddenError(), NotFoundError(), ForbiddenError("This action is unauthorized."),
     model_not_found(Router)],
    ids=["forbidden", "not-found", "policy", "model"],
)  # fmt: skip
async def test_a_reload_that_loses_access_says_so(tmp_path: Path, raised: Exception) -> None:
    async def gone(request: Request) -> Response:
        raise raised

    app = _app(tmp_path, lambda r: r.get("/classes", gone))
    visit = {"X-Inertia": "true", "X-Inertia-Version": "v1"}
    async with TestClient(app) as client:
        reload = {**visit, "X-Inertia-Partial-Component": "Classes", "X-Inertia-Partial-Data": "x"}
        (await client.get("/classes", headers=reload)).assert_inertia("Error").where(
            "message", "You don't have access to this page, or it was removed."
        )
        opened = (await client.get("/classes", headers=visit)).assert_inertia("Error")
        assert "removed" not in opened.props["message"]


async def test_a_reload_keeps_the_apps_own_refusal(tmp_path: Path) -> None:
    async def lapsed(request: Request) -> Response:
        abort(403, "Your subscription has lapsed.")

    app = _app(tmp_path, lambda r: r.get("/classes", lapsed))
    reload = {
        "X-Inertia": "true",
        "X-Inertia-Version": "v1",
        "X-Inertia-Partial-Component": "Classes",
    }
    async with TestClient(app) as client:
        (await client.get("/classes", headers=reload)).assert_inertia("Error").where(
            "message", "Your subscription has lapsed."
        )


async def test_custom_error_renderer_still_wins_on_inertia_csrf_mismatch(tmp_path: Path) -> None:
    from karu.session import ValidateCSRFToken

    async def form_page(request: Request) -> Response:
        return await inertia.render("Form", {}, request=request)

    async def save(request: Request) -> Response:
        return redirect("/form", status=303)

    def render(_request: Request, _exc: BaseException) -> Response:
        return Response(status=419, body=b"custom-419")

    def routes(r: Router) -> None:
        r.middleware(ValidateCSRFToken()).group(
            lambda g: (g.get("/form", form_page), g.post("/form", save))
        )

    app = _app(tmp_path, routes, errors=Errors(render=render))
    async with TestClient(app) as client:
        await client.get("/form", headers={"X-Inertia": "true", "X-Inertia-Version": "v1"})
        resp = await client.post(
            "/form",
            headers={
                "X-Inertia": "true",
                "X-Inertia-Version": "v1",
                "Referer": "http://localhost/form",
            },
        )
        assert resp.status_code == 419
        assert resp.text == "custom-419"
