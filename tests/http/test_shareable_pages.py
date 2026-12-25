"""``shareable()`` pages: caches may keep them, so nothing in them may come from the visitor."""

from __future__ import annotations

import contextlib
import re
from collections.abc import AsyncGenerator, Callable
from pathlib import Path
from typing import Any

import pytest

from karu import App, Options, Routes, StartupError, inertia
from karu.auth import Authenticate, set_current_user, user, via, with_user
from karu.config import DatabaseConfig, SecretStr
from karu.config.env import read_testing_env
from karu.cookie import new as new_cookie
from karu.crypt import generate_key
from karu.db import DB, open_db
from karu.feature import IdentifyVisitor, visitor
from karu.i18n import SetLocale, remember_locale
from karu.inertia import InertiaMiddleware
from karu.middleware import CacheHeaders, MiddlewareStacks, Next
from karu.routing import Router
from karu.schema.runner import Schema
from karu.session import (
    EncryptCookies,
    StartSession,
    ValidateCSRFToken,
    create_sessions_table,
    current_session,
)
from karu.testing import TestClient, TestResponse
from karu.web import Request, Response, abort, back, json_response, stream, text
from karu.web.asgi import mark_private

PUBLIC = "public, max-age=60"
VIEWS = {
    "app.html": "<body>{{ inertia_body }}</body>",
    "home.html": (
        "{{ _('Hi') }}|{{ flash('note') }}|{{ old('email') }}|{{ error('email') }}|"
        "{{ auth_user() }}"
    ),
    "form.html": "<form method='post' action='/send'>{{ csrf_field() }}</form>",
}
XHR = {"X-Inertia": "true"}


class _Member:
    id = 7

    def auth_id(self) -> int:
        return self.id


async def _member(request: Request) -> _Member | None:
    known = request.bearer_token() or request.headers.get("x-member") or request.cookies.get("who")
    return _Member() if known else None


async def _with_member(request: Request, next: Next) -> Response:
    """Middleware that has forgotten the user again by the time the response goes out."""
    with with_user(await _member(request)):
        return await next(request)


async def _whoami(request: Request) -> Response:
    """Everything a handler can find out about the visitor."""
    session = current_session()
    return json_response(
        {
            "session": session.all() if session is not None else None,
            "attached": request.session is not None,
            "user": user() is not None,
            "cookies": request.cookies,
            "token": request.bearer_token(),
            "names": sorted({k.lower() for k in request.headers} & {"cookie", "referer"}),
            "raw": [k.decode() for k, _ in request.scope["headers"] if k.lower() == b"cookie"],
            "old": request.old("email"),
            "errors": request.errors(),
        }
    )


NOBODY = {
    "session": None,
    "attached": False,
    "user": False,
    "cookies": {},
    "token": None,
    "names": [],
    "raw": [],
    "old": None,
    "errors": {},
}


async def _headers(request: Request) -> Response:
    return json_response(dict(request.headers))


async def _become_known(request: Request) -> Response:
    """Fill the session with everything that must stay out of a shared page."""
    session = request.session
    session.put("secret", "ada")
    session.user_id = 7
    session.flash("note", "for ada")
    session.flash_input({"email": "ada@example.com"})
    session.flash_errors({"email": ["Taken by ada"]})
    if request.query_params.get("locale"):
        remember_locale(request, "es")
    return text("ok")


async def _logout(request: Request) -> Response:
    request.session.invalidate()
    return text("bye")


async def _missing(_request: Request) -> Response:
    return abort(404)


async def _broken(_request: Request) -> Response:
    raise RuntimeError("broken")


async def _leave(request: Request) -> Response:
    return back(request, "/start").with_header("Cache-Control", PUBLIC)


async def _late(request: Request) -> Response:
    async def chunks() -> AsyncGenerator[str]:
        yield "cookies:"
        yield ",".join(request.cookies)
        yield f" session:{current_session()} user:{user()}"

    return stream(chunks())


async def _sets_cookie(_request: Request) -> Response:
    return text("hi").with_cookie(new_cookie("seen", "1"))


async def _binds_user(_request: Request) -> Response:
    set_current_user(_Member())
    return text("hello member")


async def _binds_user_and_forgets(_request: Request) -> Response:
    with with_user(_Member()):
        return text("hello member")


async def _asks_variant(request: Request) -> Response:
    return text(visitor(request).id)


async def _page(request: Request) -> Response:
    return await inertia.render("Home", {}, request=request)


async def _ok(_request: Request) -> Response:
    return text("sent")


def _routes(r: Router) -> None:
    def shared(g: Router) -> None:
        g.get("/whoami", _whoami)
        g.get("/headers", _headers)
        g.view("/home", "home.html")
        g.view("/form", "form.html")
        g.get("/missing", _missing)
        g.get("/broken", _broken)
        g.get("/leave", _leave)
        g.get("/late", _late)
        g.get("/sets-cookie", _sets_cookie)
        g.get("/binds", _binds_user)
        g.get("/binds-and-forgets", _binds_user_and_forgets)
        g.get("/variant", _asks_variant)
        g.get("/page", _page)
        g.middleware(via(_member).optional()).get("/guarded", _ok)
        g.middleware(_with_member).get("/wrapped", _ok)

    r.prefix("/shared").shareable().middleware(CacheHeaders(cache_control=PUBLIC)).group(shared)
    r.get("/usual", _whoami).middleware(CacheHeaders(cache_control=PUBLIC))
    r.get("/become-known", _become_known)
    r.get("/logout", _logout)
    r.view("/usual-home", "home.html")
    r.view("/contact", "form.html")
    r.get("/contact-page", _page)
    r.post("/send", _ok)


async def _share_user(request: Request, next: Next) -> Response:
    inertia.share_request("auth", lambda: {"user": request.user() and "ada"})
    return await next(request)


def _stacks(stacks: MiddlewareStacks) -> None:
    stacks.web.append(
        EncryptCookies(except_=["who"]),
        StartSession(),
        InertiaMiddleware(render_errors=True),
        _share_user,
        SetLocale(),
        ValidateCSRFToken(),
        IdentifyVisitor(),
    )


@contextlib.asynccontextmanager
async def _client(
    tmp_path: Path,
    *,
    driver: str = "memory",
    db: DB | None = None,
    middleware: Callable[[MiddlewareStacks], None] = _stacks,
) -> AsyncGenerator[TestClient]:
    views, locales = tmp_path / "views", tmp_path / "locales" / "es" / "LC_MESSAGES"
    views.mkdir()
    locales.mkdir(parents=True)
    for name, body in VIEWS.items():
        (views / name).write_text(body, encoding="utf-8")
    header = 'msgid ""\nmsgstr "Content-Type: text/plain; charset=UTF-8\\n"\n'
    (locales / "messages.po").write_text(f'{header}\nmsgid "Hi"\nmsgstr "Hola"\n', encoding="utf-8")
    env = read_testing_env(
        {
            "APP_KEY": generate_key(),
            "SESSION_DRIVER": driver,
            "SESSION_SECURE_COOKIE": "false",
        },
        root=tmp_path,
    )
    options = Options(
        env=env,
        db=db,
        views_path=str(views),
        locales_path=str(tmp_path / "locales"),
        routes=Routes(web=_routes),
        middleware=middleware,
    )
    async with TestClient(options) as client:
        yield client


@pytest.fixture
async def client(tmp_path: Path) -> AsyncGenerator[TestClient]:
    async with _client(tmp_path) as test_client:
        yield test_client


def _assert_public(resp: TestResponse) -> None:
    assert resp.headers["cache-control"] == PUBLIC
    assert "set-cookie" not in resp.headers
    assert "cookie" not in resp.headers.get("vary", "").lower().split(", ")


def _assert_not_shared(resp: TestResponse) -> None:
    directives = resp.headers.get("cache-control", "")
    assert "public" not in directives
    assert "private" in directives or "no-store" in directives


# --- what a shared cache sees ----------------------------------------------------------------


async def test_a_shareable_page_can_be_cached_and_others_stay_private(client: TestClient) -> None:
    _assert_public((await client.get("/shared/whoami")).assert_ok())
    assert not client.cookies

    usual = (await client.get("/usual")).assert_ok()
    _assert_not_shared(usual)
    assert "XSRF-TOKEN" in client.cookies


@pytest.mark.parametrize("driver", ["memory", "cookie", "file", "database"])
async def test_the_handler_finds_nothing_of_a_known_visitor(tmp_path: Path, driver: str) -> None:
    db = None
    if driver == "database":
        db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
        await create_sessions_table(Schema(db))
    try:
        async with _client(tmp_path, driver=driver, db=db) as client:
            await client.get("/become-known")
            before = dict(client.cookies)
            headers = {"Authorization": "Bearer t0ken", "Referer": "http://testserver/orders/9"}
            resp = (await client.get("/shared/whoami", headers=headers)).assert_ok()
            assert resp.json() == NOBODY
            _assert_public(resp)

            # The visit leaves the session alone: still there, with the flash data unspent.
            assert dict(client.cookies) == before
            known = (await client.get("/usual")).json()
            assert known["session"]["secret"] == "ada"
            assert known["session"]["note"] == "for ada"
            assert "/shared" not in str(known["session"].get("_previous_url"))
    finally:
        if db is not None:
            await db.close()


async def test_headers_with_credentials_are_hidden(client: TestClient) -> None:
    secret = ("Proxy-Authorization", "X-Api-Key", "X-Access-Token", "X-CSRF-Token", "X-XSRF-Token")
    resp = await client.get("/shared/headers", headers=dict.fromkeys(secret, "ada"))
    assert "ada" not in resp.json().values()
    assert "accept" in resp.json()  # negotiation still works


async def test_templates_show_no_flash_old_input_errors_or_user(client: TestClient) -> None:
    anonymous = await client.get("/shared/home")
    await client.get("/become-known")
    known = await client.get("/shared/home")
    assert "ada" not in known.text
    assert known.text == anonymous.text
    _assert_public(known)


async def test_a_saved_language_does_not_reach_a_shared_page(client: TestClient) -> None:
    await client.get("/become-known?locale=es")
    assert "Hola" in (await client.get("/usual-home")).text
    resp = await client.get("/shared/home")
    assert "Hi" in resp.text
    _assert_public(resp)
    assert "accept-language" in resp.headers["vary"].lower()


async def test_inertia_pages_share_no_user_and_never_share_the_json(client: TestClient) -> None:
    await client.get("/become-known")
    full = await client.get("/shared/page")
    _assert_public(full)
    assert "ada" not in full.text
    assert "x-inertia" in full.headers["vary"].lower()

    # An attacker's partial reload must not replace the page in the cache.
    partial = {"X-Inertia-Partial-Component": "Home", "X-Inertia-Partial-Data": "nothing"}
    version = (await client.get("/shared/page", headers=XHR)).headers.get("x-inertia-version", "")
    resp = await client.get("/shared/page", headers=XHR | partial | {"X-Inertia-Version": version})
    assert resp.headers["cache-control"] == "no-store"


async def test_a_stream_finds_nothing_after_the_headers_are_sent(client: TestClient) -> None:
    await client.get("/become-known")
    resp = await client.get("/shared/late")
    assert resp.text == "cookies: session:None user:None"
    _assert_public(resp)


async def test_errors_are_not_marked_public(client: TestClient) -> None:
    await client.get("/become-known")
    for path, status in (("missing", 404), ("broken", 500)):
        resp = await client.get(f"/shared/{path}")
        assert resp.status_code == status
        assert "public" not in resp.headers.get("cache-control", "")
        assert "set-cookie" not in resp.headers
        assert "ada" not in resp.text


async def test_back_does_not_lead_to_the_visitors_last_page(client: TestClient) -> None:
    await client.get("/usual?order=9", headers={"Accept": "text/html"})
    referer = {"Referer": "http://testserver/orders/9"}
    resp = await client.get("/shared/leave", headers=referer, follow_redirects=False)
    assert resp.headers["location"] == "/start"


# --- what still finds out who the visitor is makes the page private --------------------------


@pytest.mark.parametrize("path", ["sets-cookie", "binds", "binds-and-forgets"])
async def test_a_handler_that_names_a_visitor_is_private(client: TestClient, path: str) -> None:
    _assert_not_shared((await client.get(f"/shared/{path}")).assert_ok())


@pytest.mark.parametrize("path", ["guarded", "wrapped"])
async def test_token_guards_are_blind_or_private(client: TestClient, path: str) -> None:
    client.set_cookie("who", "ada")
    blind = await client.get(f"/shared/{path}", headers={"Authorization": "Bearer t0ken"})
    _assert_public(blind)

    _assert_not_shared(await client.get(f"/shared/{path}", headers={"X-Member": "ada"}))


async def test_acting_as_a_token_user_is_private(client: TestClient) -> None:
    with client.acting_as(_Member()):
        _assert_not_shared(await client.get("/shared/guarded"))


@pytest.mark.parametrize("make", [StartSession, lambda: _with_member])
async def test_a_visitor_known_before_routing_keeps_the_page_private(
    tmp_path: Path, make: Callable[[], Any]
) -> None:
    def stacks(stacks: MiddlewareStacks) -> None:
        stacks.global_.append(EncryptCookies(except_=["who"]), make())

    async with _client(tmp_path, middleware=stacks) as client:
        client.set_cookie("who", "ada")
        _assert_not_shared((await client.get("/shared/home")).assert_ok())


async def test_visitor_flags_are_refused(client: TestClient) -> None:
    resp = await client.get("/shared/variant")
    assert resp.status_code == 500
    assert "set-cookie" not in resp.headers


async def test_logout_does_not_change_a_shared_page(client: TestClient) -> None:
    await client.get("/become-known")
    before = await client.get("/shared/whoami")
    await client.get("/logout")
    after = await client.get("/shared/whoami")
    assert before.json() == after.json() == NOBODY
    _assert_public(after)


# --- CSRF ------------------------------------------------------------------------------------


async def test_the_first_classic_form_after_a_shared_page_is_accepted(client: TestClient) -> None:
    await client.get("/shared/home")
    form = await client.get("/contact")
    found = re.search(r'name="_token" value="([^"]+)"', form.text)
    assert found is not None
    (await client.post("/send", data={"_token": found[1]})).assert_ok()
    assert (await client.post("/send", data={"_token": "forged"})).status_code == 419


async def test_the_first_inertia_form_after_a_shared_page_is_accepted(client: TestClient) -> None:
    await client.get("/shared/page")
    assert "XSRF-TOKEN" not in client.cookies
    await client.get("/contact-page", headers=XHR)
    headers = XHR | {"X-XSRF-TOKEN": client.cookies["XSRF-TOKEN"]}
    (await client.post("/send", json={}, headers=headers)).assert_ok()
    rejected = await client.post("/send", json={}, headers=XHR, follow_redirects=False)
    assert rejected.status_code == 303
    assert rejected.headers.get("X-CSRF-Error") == "token-mismatch"


async def test_json_clients_get_a_token_from_a_usual_page_only(client: TestClient) -> None:
    accept = {"Accept": "application/json"}
    await client.get("/shared/whoami", headers=accept)
    assert (await client.post("/send", json={}, headers=accept)).status_code == 419
    await client.get("/usual", headers=accept)
    token = {"X-XSRF-TOKEN": client.cookies["XSRF-TOKEN"]}
    (await client.post("/send", json={}, headers=accept | token)).assert_ok()


async def test_a_form_on_a_shared_page_fails_loudly(client: TestClient) -> None:
    resp = await client.get("/shared/form")
    assert resp.status_code == 500
    assert "set-cookie" not in resp.headers


# --- registration ----------------------------------------------------------------------------


def _register_post(r: Router) -> None:
    r.shareable().post("/a", _ok)


def _register_any(r: Router) -> None:
    r.any("/a", _ok).shareable()


def _register_socket(r: Router) -> None:
    r.shareable().websocket("/a", _ok)


@pytest.mark.parametrize("register", [_register_post, _register_any, _register_socket])
def test_only_reads_can_be_shareable(register: Callable[[Router], None]) -> None:
    router = Router()
    register(router)
    with pytest.raises(ExceptionGroup) as caught:
        router.compile()
    assert "is shareable(), which is for GET pages only" in str(caught.value.exceptions[0])


def test_a_route_can_leave_a_shareable_group() -> None:
    router = Router()

    def pages(r: Router) -> None:
        r.get("/a", _ok)
        r.get("/b", _ok).shareable(False)
        r.shareable(False).post("/c", _ok)

    router.shareable().group(pages)
    router.compile()
    assert [route.is_shareable for route in router.routes] == [True, False, False]


# --- review findings ---------------------------------------------------------------------------


async def test_inertia_headers_alone_cannot_shape_a_cached_page(client: TestClient) -> None:
    plain = (await client.get("/shared/headers")).json()
    sneaky = {
        "X-Inertia-Partial-Component": "Home",
        "X-Inertia-Partial-Data": "nothing",
        "Precognition": "true",
    }
    seen = (await client.get("/shared/headers", headers=sneaky)).assert_ok().json()
    assert set(seen) == set(plain)


class _HeaderGuard:
    async def authenticate_request(self, request: Request) -> _Member | None:
        return _Member() if request.headers.get("x-member") else None


async def _members(_request: Request) -> Response:
    return text("members only").with_header("CDN-Cache-Control", "max-age=600")


async def test_a_guarded_page_is_private_and_global_set_locale_varies_on_language_only(
    tmp_path: Path,
) -> None:
    def routes(r: Router) -> None:
        cached = CacheHeaders(cache_control=PUBLIC)
        r.shareable().get("/members", _members).middleware(cached, Authenticate(_HeaderGuard()))
        r.shareable().get("/open", _ok).middleware(cached)

    def stacks(s: MiddlewareStacks) -> None:
        s.global_.append(SetLocale())

    locales = tmp_path / "locales" / "es" / "LC_MESSAGES"
    locales.mkdir(parents=True)
    options = Options(
        env=read_testing_env({}),
        locales_path=str(tmp_path / "locales"),
        routes=Routes(web=routes),
        middleware=stacks,
    )
    async with TestClient(options) as client:
        members = await client.get("/members", headers={"X-Member": "1"})
        _assert_not_shared(members.assert_ok())
        assert "cdn-cache-control" not in members.headers
        _assert_public(await client.get("/open"))


def test_a_shareable_route_cannot_be_precognitive() -> None:
    def routes(r: Router) -> None:
        r.shareable().get("/search", _ok).precognitive()

    with pytest.raises(StartupError, match="precognitive"):
        App(Options(env=read_testing_env({}), routes=Routes(web=routes)))


async def test_cache_headers_for_cdns_go_but_page_assembly_stays() -> None:
    response = (
        text("hi")
        .with_header("X-Accel-Expires", "600")
        .with_header("Surrogate-Control", 'content="ESI/1.0"')
        .with_header("CDN-Cache-Control", "max-age=600")
    )
    both = response.with_header("Surrogate-Control", 'content="ESI/1.0", max-age=600')
    assert mark_private(both).headers["surrogate-control"] == 'content="ESI/1.0"'
    private = mark_private(response)
    assert private.headers["surrogate-control"] == 'content="ESI/1.0"'
    assert "x-accel-expires" not in private.headers
    assert "cdn-cache-control" not in private.headers


async def test_an_xhr_is_never_stored_and_keeps_its_header(client: TestClient) -> None:
    headers = {"X-Requested-With": "XMLHttpRequest"}
    resp = (await client.get("/shared/headers", headers=headers)).assert_ok()
    assert resp.json()["x-requested-with"] == "XMLHttpRequest"
    assert resp.headers["cache-control"] == "no-store"
    assert "accept" in (await client.get("/shared/whoami")).headers["vary"].lower()
