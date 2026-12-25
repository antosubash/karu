"""Expired, forbidden and throttled pages say what happened and offer a way on."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from karu import Options, Routes
from karu.config.env import read_testing_env
from karu.db import ForeignKeyViolationError
from karu.inertia import InertiaMiddleware
from karu.middleware import MiddlewareStacks
from karu.session import MemorySessionStore, StartSession, ValidateCSRFToken
from karu.testing import TestClient
from karu.view import ViewEngine
from karu.web import Request, Response, TooManyAttemptsError, abort, html

_HTML = {"Accept": "text/html"}
_JSON = {"Accept": "application/json"}
_FORM = "http://localhost/contact?topic=a&b=1"


def _routes(r: Any) -> None:
    async def form(request: Request) -> Response:
        return html("form")

    async def forbidden(request: Request) -> Response:
        abort(403)

    async def refused(request: Request) -> Response:
        abort(403, "Only the owner can do this.")

    async def busy(request: Request) -> Response:
        raise TooManyAttemptsError()

    async def wait(request: Request) -> Response:
        raise TooManyAttemptsError(retry_after=30)

    async def linked(request: Request) -> Response:
        raise ForeignKeyViolationError("FOREIGN KEY constraint failed: DELETE FROM secret_table")

    r.get("/contact", form)
    r.middleware(ValidateCSRFToken()).group(lambda g: g.post("/contact", form))
    r.get("/forbidden", forbidden)
    r.get("/refused", refused)
    r.get("/busy", busy)
    r.get("/wait", wait)
    r.post("/wait", wait)
    r.get("/linked", linked)


def _options(**kw: Any) -> Options:
    store = MemorySessionStore()

    def mw(stacks: MiddlewareStacks) -> None:
        stacks.web.append(StartSession(store, lottery=(0, 100)))

    env = read_testing_env({"SESSION_SECURE_COOKIE": "false", "APP_DEBUG": "false"})
    return Options(env=env, routes=Routes(web=_routes), middleware=mw, **kw)


async def test_an_expired_form_says_so_and_links_back_to_the_form() -> None:
    async with TestClient(_options()) as client:
        page = await client.post("/contact", headers=_HTML | {"Referer": _FORM})
    page.assert_status(419).assert_see("This page expired. Please try again.")
    assert "CSRF" not in page.text
    assert '<a href="http://localhost/contact?topic=a&amp;b=1">Try again</a>' in page.text


@pytest.mark.parametrize(
    "referer", [None, "https://evil.example/contact", "javascript:alert(1)", "//evil.example"]
)
async def test_an_expired_form_never_links_to_another_site(referer: str | None) -> None:
    headers = _HTML | ({"Referer": referer} if referer else {})
    async with TestClient(_options()) as client:
        page = await client.post("/contact", headers=headers)
    page.assert_status(419)
    assert "<a " not in page.text


async def test_a_throttled_page_links_to_itself() -> None:
    async with TestClient(_options()) as client:
        page = await client.get("/wait?page=2", headers=_HTML)
        busy = await client.get("/busy", headers=_HTML)
        sent = await client.post("/wait", headers=_HTML | {"Referer": _FORM})
    page.assert_status(429).assert_see("Please wait 30 s and try again.")
    assert '<a href="http://localhost/wait?page=2">Try again</a>' in page.text
    busy.assert_see("Too many attempts. Please wait a moment and try again.")
    assert 'href="http://localhost/contact?topic=a&amp;b=1"' in sent.text


async def test_a_forbidden_page_explains_and_keeps_an_apps_own_reason() -> None:
    async with TestClient(_options()) as client:
        page = await client.get("/forbidden", headers=_HTML)
        own = await client.get("/refused", headers=_HTML)
        api = await client.get("/forbidden", headers=_JSON)
    page.assert_status(403).assert_see("You don&#x27;t have access to this page.")
    assert "<a " not in page.text
    own.assert_see("Only the owner can do this.")
    assert api.json() == {"message": "Forbidden"}


async def test_an_error_view_gets_the_retry_url(tmp_path: Path) -> None:
    (tmp_path / "errors").mkdir()
    (tmp_path / "errors" / "4xx.html").write_text("{{ status }}|{{ message }}|{{ retry_url }}")
    async with TestClient(_options()) as client:
        client.app._views = ViewEngine(tmp_path)
        expired = await client.post("/contact", headers=_HTML | {"Referer": _FORM})
        forbidden = await client.get("/forbidden", headers=_HTML)
    assert expired.text == (
        "419|This page expired. Please try again.|http://localhost/contact?topic=a&amp;b=1"
    )
    assert forbidden.text == "403|You don&#39;t have access to this page.|None"


async def test_a_row_that_others_need_is_a_conflict_and_no_sql_is_shown() -> None:
    async with TestClient(_options()) as client:
        page = await client.get("/linked", headers=_HTML)
        api = await client.get("/linked", headers=_JSON)
    page.assert_status(409)
    api.assert_status(409)
    assert "secret_table" not in page.text + api.text


async def test_the_inertia_error_component_gets_the_retry_url(tmp_path: Path) -> None:
    def routes(r: Any) -> None:
        async def busy(request: Request) -> Response:
            raise TooManyAttemptsError()

        r.middleware(InertiaMiddleware(render_errors=True)).group(lambda g: g.get("/busy", busy))

    def mw(stacks: MiddlewareStacks) -> None:
        stacks.web.append(StartSession(MemorySessionStore(), lottery=(0, 100)))

    env = read_testing_env({"SESSION_SECURE_COOKIE": "false", "APP_DEBUG": "false"})
    options = Options(env=env, routes=Routes(web=routes), middleware=mw)
    (tmp_path / "app.html").write_text("<body>{{ inertia() }}</body>")
    async with TestClient(options) as client:
        client.app._views = ViewEngine(tmp_path)
        page = await client.get("/busy", headers=client.inertia_headers())
    error = page.assert_status(429).assert_inertia("Error")
    error.where("retry_url", "http://localhost/busy")
    error.where("message", "Too many attempts. Please wait a moment and try again.")


async def test_an_error_page_links_to_the_first_page_if_there_is_one() -> None:
    async def fail(request: Request) -> Response:
        abort(404)

    def routes(r: Any) -> None:
        r.get("/", fail)

    env = read_testing_env({"APP_DEBUG": "false"})
    async with TestClient(Options(env=env, routes=Routes(web=routes))) as client:
        missing = await client.get("/nope", headers=_HTML)
        first = await client.get("/", headers=_HTML)
        assert client.app.theme_stylesheet.url in missing.text
    assert '<a href="/" rel="noreferrer">Back home</a>' in missing.text
    assert "<a " not in first.assert_status(404).text
    async with TestClient(Options(env=env)) as client:
        assert "<a " not in (await client.get("/nope", headers=_HTML)).text
