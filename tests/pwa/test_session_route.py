"""``/_karu/pwa/session`` uses the session of the app's pages, and never replaces one."""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Callable
from typing import Any

import pytest
from pwa_helpers import People, Person

from karu import App, Options, Routes
from karu.auth import Authenticate, SessionGuard, via
from karu.config import read_testing_env
from karu.middleware import MiddlewareStacks
from karu.pwa import PWA
from karu.routing import Router
from karu.session import EncryptCookies, MemorySessionStore, StartSession
from karu.testing import TestClient
from karu.view import view
from karu.web import Request, Response, text

_META = re.compile(r'<meta name="karu-user" content="([^"]*)"')
_PATH = re.compile(r'"session":"([^"]+)"')


async def _show(_request: Request) -> Response:
    return view("page")


async def _login(request: Request) -> Response:
    ada = await request.app.users.find_by_id("ada")
    await request.app.session_guard.login(request, ada)
    return text("Hello")


async def _who(request: Request) -> Response:
    return text(str(request.session.user_id))


def _app(
    tmp_path: Any,
    pages: tuple[Any, ...],
    *,
    stacks: Callable[[MiddlewareStacks], Any] | None = None,
    other: tuple[Any, ...] = (),
    env: dict[str, str] | None = None,
    configure: Any = None,
) -> App:
    """An app whose pages run ``pages``, with a page of another area that runs ``other``."""
    (tmp_path / "page.html").write_text("<head>{{ pwa_head() }}</head>", "utf-8")

    def web(router: Router) -> None:
        def register(group: Router) -> None:
            group.get("/app/login", _login)
            group.get("/app/form", _show)
            group.get("/app/who", _who)

        router.middleware(*pages).group(register)
        router.middleware(*other).group(lambda area: area.get("/app/other", _show))

    return App(
        Options(
            env=read_testing_env(env or {}),
            configure=configure,
            pwa=PWA(),
            views_path=str(tmp_path),
            users=People(),
            routes=Routes(web=web),
            middleware=stacks,
        )
    )


async def _ask(client: TestClient) -> Any:
    """Ask at the address that the worker knows."""
    found = _PATH.search((await client.get("/sw.js")).text)
    assert found is not None
    return await client.get(found[1])


async def _mark(client: TestClient, path: str = "/app/form") -> str | None:
    found = _META.search((await client.get(path)).text)
    return found[1] if found else None


async def _check(app: App) -> None:
    async with TestClient(app) as client:
        assert await _mark(client) == ""
        assert (await _ask(client)).json()["owners"] == [""]
        (await client.get("/app/login")).assert_ok()
        mark = await _mark(client)
        assert mark
        for _ in range(2):
            answer = await _ask(client)
            answer.assert_ok()
            assert answer.json()["owners"] == [mark]
        assert (await client.get("/app/who")).text == "ada"  # still signed in


@pytest.mark.parametrize("stack", ["global", "web"])
async def test_a_session_from_a_middleware_stack(tmp_path: Any, stack: str) -> None:
    def add(stacks: MiddlewareStacks) -> None:
        stacks.for_name(stack).append(EncryptCookies(), StartSession())

    await _check(_app(tmp_path, (), stacks=add))


async def test_a_session_in_the_bare_stack_too(tmp_path: Any) -> None:
    def add(stacks: MiddlewareStacks) -> None:
        stacks.bare.append(EncryptCookies(), StartSession())

    await _check(_app(tmp_path, (EncryptCookies(), StartSession()), stacks=add))


async def test_cookies_that_the_global_stack_decrypts(tmp_path: Any) -> None:
    def add(stacks: MiddlewareStacks) -> None:
        stacks.global_.append(EncryptCookies())

    await _check(_app(tmp_path, (StartSession(),), stacks=add))


@pytest.mark.parametrize(
    "pages",
    [
        lambda: (EncryptCookies(), StartSession(MemorySessionStore())),
        lambda: (EncryptCookies(except_=["karu_session"]), StartSession()),
        lambda: (StartSession(MemorySessionStore()),),
        lambda: (StartSession(),),
    ],
    ids=["store", "readable cookie", "no encryption, store", "no encryption"],
)
async def test_a_session_with_settings_of_its_own(
    tmp_path: Any, pages: Callable[[], tuple[Any, ...]]
) -> None:
    for driver in ("cookie", "memory"):
        await _check(_app(tmp_path, pages(), env={"SESSION_DRIVER": driver}))


async def test_the_address_is_where_the_cookie_is_sent(tmp_path: Any) -> None:
    app = _app(
        tmp_path,
        (EncryptCookies(), StartSession()),
        configure=lambda cfg, _: dataclasses.replace(
            cfg, session=dataclasses.replace(cfg.session, path="/app")
        ),
    )
    await _check(app)
    async with TestClient(app) as client:
        assert '"session":"/app/_karu/pwa/session"' in (await client.get("/sw.js")).text


async def test_a_session_that_cannot_be_read_is_not_replaced(tmp_path: Any) -> None:
    store = MemorySessionStore()
    for stacks, pages in (
        (None, (EncryptCookies(), StartSession(store))),
        (lambda all_: all_.global_.append(EncryptCookies(), StartSession(store)), ()),
    ):
        app = _app(tmp_path, pages, stacks=stacks)
        async with TestClient(app) as client:
            for cookie in ("karu_session=not-a-session", f"karu_session={'a' * 64}"):
                res = await client.get("/_karu/pwa/session", headers={"Cookie": cookie})
                res.assert_status(409)
                assert "set-cookie" not in res.headers
                assert "owners" not in res.text


async def test_a_page_with_another_session_has_no_mark(tmp_path: Any) -> None:
    """The worker would ask about the wrong session, and never send the form."""
    store = MemorySessionStore()
    pages = (EncryptCookies(), StartSession(store))
    app = _app(tmp_path, pages, other=(EncryptCookies(), StartSession(MemorySessionStore())))
    async with TestClient(app) as client:
        assert await _mark(client) == ""
        assert await _mark(client, "/app/other") is None
    same = _app(tmp_path, pages, other=(EncryptCookies(), StartSession(store)))
    async with TestClient(same) as client:
        assert await _mark(client, "/app/other") == ""


async def test_an_app_without_a_session_has_no_address(tmp_path: Any) -> None:
    async with TestClient(_app(tmp_path, ())) as client:
        (await _ask(client)).assert_not_found()


class _Admin(Person):
    pass


_ROOT = _Admin("root")


def _two_kinds(tmp_path: Any, admin_cookie: str) -> App:
    """An app where customers and admins each have a guard, and log in in the same browser."""
    (tmp_path / "page.html").write_text("<head>{{ pwa_head() }}</head>", "utf-8")
    admins = SessionGuard(People({"root": _ROOT}), cookie_name=admin_cookie)

    async def login(request: Request) -> Response:
        ada = await request.app.users.find_by_id("ada")
        await request.app.session_guard.login(request, ada, remember=True)
        return text("Hello")

    async def admin_login(request: Request) -> Response:
        await admins.login(request, _ROOT, remember=True)
        return text("Hello")

    customer = via(lambda request: request.app.session_guard.authenticate_request(request))

    def web(router: Router) -> None:
        def register(group: Router) -> None:
            group.get("/login", login)
            group.get("/admin/login", admin_login)
            group.get("/form", _show)
            group.middleware(customer.optional(), Authenticate(admins)).group(
                lambda area: area.get("/admin", _who)
            )

        router.middleware(EncryptCookies(), StartSession()).group(register)

    options = Options(
        env=read_testing_env({}),
        pwa=PWA(),
        views_path=str(tmp_path),
        users=People(),
        routes=Routes(web=web),
    )
    return App(options)


async def test_a_remember_cookie_does_not_replace_the_login_of_another_guard(tmp_path: Any) -> None:
    async with TestClient(_two_kinds(tmp_path, "admin_remember")) as client:
        (await client.get("/login")).assert_ok()
        customer = await _mark(client, "/form")
        (await client.get("/admin/login")).assert_ok()
        answer = await _ask(client)
        answer.assert_ok()
        assert answer.json()["owners"] == [await _mark(client, "/form")] != [customer]
        assert (await client.get("/admin")).text == "root"


async def test_a_guard_leaves_the_remember_cookie_of_another_kind_of_user(tmp_path: Any) -> None:
    async with TestClient(_two_kinds(tmp_path, "karu_remember")) as client:
        (await client.get("/admin/login")).assert_ok()
        cookie = client.cookies["karu_remember"]
    async with TestClient(_two_kinds(tmp_path, "karu_remember")) as client:  # no session
        page = await client.get("/admin", headers={"Cookie": f"karu_remember={cookie}"})
        page.assert_ok()
        assert page.text == "root"


async def test_asking_changes_no_cookie_of_a_known_session(tmp_path: Any) -> None:
    """The page that is open may have another session, whose token is in the same cookie."""
    async with TestClient(_app(tmp_path, (EncryptCookies(), StartSession()))) as client:
        await client.get("/app/login")
        answer = await _ask(client)
        answer.assert_ok()
        assert "set-cookie" not in answer.headers
