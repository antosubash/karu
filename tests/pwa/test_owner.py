"""Whose forms a browser keeps: the mark in the page, the renewed session, and the logout."""

from __future__ import annotations

import re
from typing import Any

import pytest
from pwa_helpers import LoginRoutes, People

from karu import App, Options, Routes
from karu.config import read_testing_env
from karu.crypt import generate_key
from karu.pwa import PWA
from karu.pwa.owner import KEEP_FORMS_FOR, LEFT_COOKIE
from karu.pwa.runtime import ASSETS_DIR
from karu.routing import Router
from karu.session import EncryptCookies, StartSession
from karu.testing import TestClient
from karu.view import view
from karu.web import Request, Response

SESSION = "/_karu/pwa/session"
_META = re.compile(
    r'<meta name="karu-user" content="([^"]*)" data-session="(\w{16})" data-at="\d{13}">'
)


async def _show(_request: Request) -> Response:
    return view("page").with_header("Cache-Control", "public, max-age=60")


def _app(tmp_path: Any, pwa: PWA | None = PWA(), **env: str) -> App:  # noqa: B008
    (tmp_path / "page.html").write_text("<head>{{ pwa_head() }}</head>", "utf-8")

    def web(router: Router) -> None:
        LoginRoutes(lambda group: group.get("/form", _show))(router)
        router.get("/shared", _show).shareable()
        router.middleware(EncryptCookies(), StartSession()).group(
            lambda group: group.get("/shared-late", _show).shareable()
        )
        router.get("/plain", _show)

    options = Options(
        env=read_testing_env(env), pwa=pwa, views_path=str(tmp_path), users=People(),
        routes=Routes(web=web),
    )  # fmt: skip
    return App(options)


async def _mark(client: TestClient) -> str:
    found = _META.search((await client.get("/form")).text)
    assert found is not None
    return found[1]


async def test_the_mark_is_of_the_user_and_names_nobody(tmp_path: Any) -> None:
    async with TestClient(_app(tmp_path)) as client:
        assert await _mark(client) == ""
        await client.get("/login/ada")
        ada = await _mark(client)
        assert re.fullmatch(r"[0-9a-f]{32}", ada)
        await client.get("/login/bob")
        assert await _mark(client) not in ("", ada)
        await client.get("/expire")
        assert await _mark(client) == ""
        await client.get("/login/ada")
        assert await _mark(client) == ada  # in a new session, too
    async with TestClient(_app(tmp_path, APP_KEY=generate_key())) as client:
        await client.get("/login/ada")
        assert await _mark(client) != ada


async def test_a_page_with_a_mark_is_private_and_a_shareable_one_has_none(tmp_path: Any) -> None:
    async with TestClient(_app(tmp_path)) as client:
        for login in (None, "/login/ada"):
            if login:
                await client.get(login)
            res = await client.get("/form")
            assert "private" in res.headers["cache-control"]
            assert "public" not in res.headers["cache-control"]
            for path in ("/shared", "/shared-late", "/plain"):
                res = await client.get(path)
                assert "karu-user" not in res.text
                assert "public" in res.headers["cache-control"]


async def test_a_session_from_the_global_middleware_gives_a_shareable_page_no_mark(
    tmp_path: Any,
) -> None:
    (tmp_path / "page.html").write_text("<head>{{ pwa_head() }}</head>", "utf-8")
    options = Options(
        env=read_testing_env({}), pwa=PWA(), views_path=str(tmp_path),
        middleware=lambda stacks: stacks.global_.append(EncryptCookies(), StartSession()),
        routes=Routes(web=lambda router: router.get("/shared", _show).shareable()),
    )  # fmt: skip
    async with TestClient(App(options)) as client:
        assert "karu-user" not in (await client.get("/shared")).text


async def test_a_mark_is_private_without_any_cookie_in_the_answer(tmp_path: Any) -> None:
    """As when a logout in another tab ended the session while the page was being made."""
    (tmp_path / "page.html").write_text("<head>{{ pwa_head() }}</head>", "utf-8")

    async def without_cookies(request: Request, next: Any) -> Response:
        return (await next(request))._clone(cookies=[])

    def web(router: Router) -> None:
        router.middleware(without_cookies, EncryptCookies(), StartSession()).group(
            lambda group: group.get("/form", _show)
        )

    routes = Routes(web=web)
    env = read_testing_env({})
    options = Options(env=env, pwa=PWA(), views_path=str(tmp_path), routes=routes)
    async with TestClient(App(options)) as client:
        res = await client.get("/form")
        assert _META.search(res.text)
        assert "set-cookie" not in res.headers
        assert res.headers["cache-control"].startswith("private")


async def test_the_session_answer_says_who_is_signed_in(tmp_path: Any) -> None:
    async with TestClient(_app(tmp_path)) as client:
        res = await client.get(SESSION)
        res.assert_ok()
        assert res.headers["cache-control"] == "no-store"
        assert res.json()["owners"] == [""]
        guest_token = res.json()["token"]
        await client.get("/login/ada")
        answer = (await client.get(SESSION)).json()
        page = _META.search((await client.get("/form")).text)
        assert page is not None
        assert answer["owners"] == [page[1]]
        assert answer["session"] == page[2]
        assert answer["token"] != guest_token  # so a form can't go out for the next user
        cross = await client.get(SESSION, headers={"Sec-Fetch-Site": "cross-site"})
        cross.assert_forbidden()


async def test_the_session_answer_renews_an_expired_session(tmp_path: Any) -> None:
    async with TestClient(_app(tmp_path)) as client:
        await client.get("/login/ada?remember=1")
        ada = await _mark(client)
        await client.get("/expire")
        assert (await client.get(SESSION)).json()["owners"] == [ada]


async def test_a_remembered_user_is_no_guest_before_the_cookie_is_checked(tmp_path: Any) -> None:
    app = _app(tmp_path)
    async with TestClient(app) as client:
        await client.get("/login/ada?remember=1")
        ada = await _mark(client)
        await client.get("/expire")
        res = await client.get("/form")
        assert re.search(
            r'<meta name="karu-user" data-session="\w{16}" data-at="\d{13}">', res.text
        )
        assert "private" in res.headers["cache-control"]
        assert (await client.get(SESSION)).json()["owners"] == [ada]
        assert await _mark(client) == ada
        # A logout elsewhere has cancelled the cookie, so whoever has it is a guest.
        await client.get("/expire")
        users: Any = app.users
        users.known["ada"].token = "another"
        assert (await client.get(SESSION)).json()["owners"] == [""]


async def test_a_login_that_a_new_password_ended_does_not_count(tmp_path: Any) -> None:
    app = _app(tmp_path)
    async with TestClient(app) as client:
        await client.get("/login/ada")
        users: Any = app.users
        users.known["ada"].password = "another hash"
        assert (await client.get(SESSION)).json()["owners"] == [""]


async def test_a_new_app_key_still_knows_the_old_marks(tmp_path: Any) -> None:
    old, new = generate_key(), generate_key()
    async with TestClient(_app(tmp_path, APP_KEY=old)) as client:
        await client.get("/login/ada")
        before = await _mark(client)
    app = _app(tmp_path, APP_KEY=new, APP_PREVIOUS_KEYS=old)
    async with TestClient(app) as client:
        await client.get("/login/ada")
        now = await _mark(client)
        assert (await client.get(SESSION)).json()["owners"] == [now, before]


async def test_only_a_logout_tells_the_browser_to_delete(tmp_path: Any) -> None:
    def left(res: Any) -> list[str]:
        return [c for c in res.headers.get_list("set-cookie") if c.startswith(LEFT_COOKIE)]

    async with TestClient(_app(tmp_path)) as client:
        await client.get("/login/ada")
        ada = await _mark(client)
        assert left(await client.get("/expire")) == []
        assert left(await client.get("/logout")) == []  # nobody was signed in any more
        await client.get("/login/ada")
        [cookie] = left(await client.get("/logout"))
        assert cookie.startswith(f"{LEFT_COOKIE}{ada}=1")  # readable, not encrypted
        assert "httponly" not in cookie.lower()
        assert f"max-age={KEEP_FORMS_FOR}" in cookie.lower()
    for pwa in (None, PWA(enabled=False)):
        async with TestClient(_app(tmp_path, pwa)) as client:
            await client.get("/login/ada")
            assert left(await client.get("/logout")) == []


def test_the_script_keeps_forms_as_long_as_the_server_says() -> None:
    worker = (ASSETS_DIR / "sw-queue.js").read_text("utf-8")
    assert f"MAX_AGE = {KEEP_FORMS_FOR // 86400} * 86_400_000" in worker
    for name in ("sw-store.js", "pwa-queue.js"):
        assert f'LEFT = "{LEFT_COOKIE}"' in (ASSETS_DIR / name).read_text("utf-8")


@pytest.mark.parametrize("name", ["sw-store.js", "sw-queue.js", "pwa-queue.js"])
async def test_the_app_serves_the_scripts_of_the_queue(tmp_path: Any, name: str) -> None:
    async with TestClient(_app(tmp_path)) as client:
        worker = (await client.get("/sw.js")).text
        source = (ASSETS_DIR / name).read_text("utf-8")
        if name.startswith("sw-"):
            assert source in worker
        else:
            assert f'src="/vendor/karu-pwa/{name}?v=' in (await client.get("/form")).text
            assert name in worker  # kept for the offline page
