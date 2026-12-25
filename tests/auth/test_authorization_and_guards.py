"""Round-5 web regressions: un-awaited authorization fails closed, auth.id() fallbacks."""

from __future__ import annotations

import gc
import warnings
from dataclasses import dataclass
from typing import Any

import pytest

from karu import Options, Routes
from karu.auth import Ability, allows, authorize, denies, require_user, set_current_user
from karu.auth import id as auth_id
from karu.config.env import read_testing_env
from karu.testing import TestClient
from karu.web import Request, json_response

JSON = {"Accept": "application/json"}


@dataclass
class _Student:
    name: str = "stu"

    def auth_id(self) -> str:
        return self.name


def _deny_all(_user: Any) -> bool:
    return False


DENY = Ability(_deny_all)


def _app(handlers: dict[str, Any], *, env: dict[str, str] | None = None) -> Options:
    def routes(r: Any) -> None:
        for path, fn in handlers.items():
            r.post(path, fn)

    async def bind_user(req: Request, nxt: Any) -> Any:
        set_current_user(_Student())
        return await nxt(req)

    def middleware(stacks: Any) -> None:
        stacks.api.append(bind_user)

    return Options(
        env=read_testing_env(env or {}),
        routes=Routes(web=None, api=routes),
        middleware=middleware,
    )


# --- classroom#4: a missing `await authorize(...)` must never allow the request --------------


async def test_unawaited_authorize_fails_closed_with_500() -> None:
    ran: list[str] = []

    async def store(request: Request) -> Any:
        authorize(DENY)  # type: ignore[unused-awaitable]  # the footgun under test
        ran.append("wrote")
        return json_response({"ok": True}, status=201)

    async with TestClient(_app({"/courses": store})) as client:
        resp = await client.post("/api/courses", headers=JSON)
    assert resp.status_code == 500
    assert resp.headers.get("x-karu-reason") == "authorization-not-awaited"
    assert "await" in resp.json()["message"]


async def test_unawaited_authorize_fails_closed_in_production() -> None:
    async def store(request: Request) -> Any:
        authorize(DENY)  # type: ignore[unused-awaitable]
        return json_response({"ok": True}, status=201)

    env = {"APP_ENV": "production", "APP_DEBUG": "false"}
    async with TestClient(_app({"/courses": store}, env=env)) as client:
        resp = await client.post("/api/courses", headers=JSON)
    assert resp.status_code == 500


async def test_awaited_authorize_still_denies_and_allows() -> None:
    async def denied(request: Request) -> Any:
        await authorize(DENY)
        return json_response({"ok": True})

    async def allowed(request: Request) -> Any:
        await authorize(Ability(lambda u: True))
        return json_response({"ok": True})

    async with TestClient(_app({"/d": denied, "/a": allowed})) as client:
        assert (await client.post("/api/d", headers=JSON)).status_code == 403
        assert (await client.post("/api/a", headers=JSON)).status_code == 200


async def test_unawaited_allows_cannot_be_used_as_a_bool() -> None:
    async def store(request: Request) -> Any:
        if allows(DENY):  # type: ignore[truthy-bool]
            return json_response({"ok": True})
        return json_response({"ok": False})

    async def store2(request: Request) -> Any:
        return json_response({"denied": await denies(DENY), "allowed": await allows(DENY)})

    async with TestClient(_app({"/x": store, "/y": store2})) as client:
        assert (await client.post("/api/x", headers=JSON)).status_code == 500
        assert (await client.post("/api/y", headers=JSON)).json() == {
            "denied": True,
            "allowed": False,
        }


async def test_handler_returning_a_coroutine_names_the_missing_await() -> None:
    async def make() -> Any:
        return json_response({"ok": True})

    async def store(request: Request) -> Any:
        return make()

    async with TestClient(_app({"/c": store})) as client:
        resp = await client.post("/api/c", headers=JSON)
    assert resp.status_code == 500
    assert "forget" in resp.json()["message"] and "await" in resp.json()["message"]


def test_unawaited_authorize_outside_a_request_warns() -> None:
    pending = authorize(DENY)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        del pending
        gc.collect()
    assert any("never awaited" in str(w.message) for w in caught)


# --- polls#4 / ledger#9: auth.id() for minimal principals ---------------------------------------


async def test_auth_id_uses_auth_id_or_id_for_any_bound_principal() -> None:
    @dataclass
    class _HasId:
        id: int

    @dataclass
    class _Opaque:
        name: str

    async def who(request: Request) -> Any:
        out: dict[str, Any] = {}
        set_current_user(_Student("g1"))
        out["auth_id"] = auth_id()
        set_current_user(_HasId(7))
        out["id"] = auth_id()
        set_current_user(None)
        out["none"] = auth_id()
        set_current_user(_Opaque("x"))
        with pytest.raises(TypeError, match="auth_id"):
            auth_id()
        return json_response(out)

    async with TestClient(_app({"/who": who})) as client:
        resp = await client.post("/api/who", headers=JSON)
    assert resp.json() == {"auth_id": "g1", "id": 7, "none": None}


async def test_start_session_applies_pending_auth_cookies_on_guest_routes() -> None:
    import hashlib

    from karu import Options, Routes
    from karu.auth import SessionGuard
    from karu.crypt import generate_key
    from karu.routing import Router
    from karu.session import EncryptCookies, StartSession

    @dataclass
    class _RememberUser:
        id: int
        email: str
        password: str = "hashed"
        _token: str | None = None

        def auth_id(self) -> int:
            return self.id

        def auth_password(self) -> str:
            return self.password

        def remember_token(self) -> str | None:
            return self._token

        def set_remember_token(self, token: str | None) -> None:
            self._token = token

    class _MemUsers:
        def __init__(self, user: _RememberUser) -> None:
            self.user = user

        async def find_by_id(self, user_id: int | str) -> _RememberUser | None:
            return self.user if str(user_id) == str(self.user.id) else None

        async def find_by_email(self, email: str) -> _RememberUser | None:
            return self.user if email == self.user.email else None

        async def update_remember_token(self, user: _RememberUser, raw_token: str | None) -> None:
            user.set_remember_token(
                hashlib.sha256(raw_token.encode()).hexdigest() if raw_token else None
            )

        async def update_password(
            self, user: _RememberUser, hashed_password: str, *, verified: str | None = None
        ) -> bool:
            if verified not in (None, user.password):
                return False
            user.password = hashed_password
            return True

    u = _RememberUser(id=1, email="ada@example.com")
    users = _MemUsers(u)

    def _web(router: Router) -> None:
        mw = (EncryptCookies(), StartSession())

        async def login_route(request: Request) -> Any:
            assert request.app is not None
            await request.app.session_guard.login(request, u, remember=True)
            return json_response({"logged_in": True})

        async def logout_route(request: Request) -> Any:
            assert request.app is not None
            await request.app.session_guard.logout(request)
            return json_response({"logged_out": True})

        router.middleware(*mw).post("/guest-login", login_route)
        router.middleware(*mw).post("/guest-logout", logout_route)

    opts = Options(
        routes=Routes(web=_web),
        users=users,
    )
    async with TestClient(
        opts, env={"APP_KEY": generate_key(), "SESSION_SECURE_COOKIE": "false"}
    ) as client:
        assert isinstance(client.app.session_guard, SessionGuard)
        res = await client.post("/guest-login")
        res.assert_ok()
        assert "karu_remember" in client.cookies
        assert u.remember_token() is not None

        out = await client.post("/guest-logout")
        out.assert_ok()
        assert "karu_remember" not in client.cookies
        assert u.remember_token() is None


async def test_starter_template_share_inertia_props_resolves_session_user_on_public_route() -> None:
    import types
    from pathlib import Path

    import karu
    from karu import Options, Routes, inertia
    from karu.crypt import generate_key
    from karu.inertia import InertiaMiddleware
    from karu.routing import Router
    from karu.session import EncryptCookies, StartSession

    @dataclass
    class _User:
        id: int
        name: str
        email: str
        _token: str | None = None

        def auth_id(self) -> int:
            return self.id

        def auth_password(self) -> str:
            return "hashed"

        def remember_token(self) -> str | None:
            return self._token

        def set_remember_token(self, token: str | None) -> None:
            self._token = token

    class _Users:
        def __init__(self, u: _User) -> None:
            self._u = u

        async def find_by_id(self, user_id: int | str) -> _User | None:
            return self._u if str(user_id) == str(self._u.id) else None

        async def find_by_email(self, email: str) -> _User | None:
            return self._u if email == self._u.email else None

        async def update_remember_token(self, user: _User, raw_token: str | None) -> None:
            del user, raw_token

        async def update_password(
            self, user: _User, hashed_password: str, *, verified: str | None = None
        ) -> bool:
            del user, hashed_password, verified
            return True

    template_mw = (
        Path(karu.__file__).resolve().parent / "_starter_template" / "app" / "middleware.py"
    )
    source = template_mw.read_text(encoding="utf-8").replace(
        "from app.models import User", "User = _TestUser"
    )
    mod = types.ModuleType("karu_test_share_inertia_props")
    mod.__dict__["_TestUser"] = _User
    exec(compile(source, str(template_mw), "exec"), mod.__dict__)  # noqa: S102
    share_cls = mod.__dict__["ShareInertiaProps"]

    ada = _User(id=42, name="Ada", email="ada@example.com")

    def _web(router: Router) -> None:
        mw = (EncryptCookies(), StartSession(), InertiaMiddleware(), share_cls())

        async def login_route(request: Request) -> Any:
            assert request.app is not None
            await request.app.session_guard.login(request, ada)
            return json_response({"ok": True})

        async def public_home(request: Request) -> Any:
            del request
            return await inertia.render("Welcome", {})

        router.middleware(*mw).post("/login", login_route)
        router.middleware(*mw).get("/", public_home)

    opts = Options(routes=Routes(web=_web), users=_Users(ada))
    async with TestClient(
        opts, env={"APP_KEY": generate_key(), "SESSION_SECURE_COOKIE": "false"}
    ) as client:
        guest = await client.inertia().get("/")
        guest.assert_ok()
        assert guest.json()["props"]["auth"]["user"] is None

        (await client.post("/login")).assert_ok()

        authed = await client.inertia().get("/")
        authed.assert_ok()
        assert authed.json()["props"]["auth"]["user"] == {
            "id": 42,
            "name": "Ada",
            "email": "ada@example.com",
        }


# --- auth.require_user() -----------------------------------------------------------------------


async def test_require_user_returns_the_signed_in_user_or_answers_401() -> None:
    class _Teacher(_Student):
        pass

    async def anyone(request: Request) -> Any:
        return json_response({"name": require_user().name})

    async def student(request: Request) -> Any:
        return json_response({"name": require_user(_Student).name})

    async def teacher(request: Request) -> Any:
        return json_response({"name": require_user(_Teacher).name})

    async def guest(request: Request) -> Any:
        set_current_user(None)
        return await student(request)

    handlers = {"/anyone": anyone, "/student": student, "/teacher": teacher, "/guest": guest}
    env = {"APP_ENV": "production", "APP_DEBUG": "false"}
    async with TestClient(_app(handlers, env=env)) as client:
        assert (await client.post("/api/anyone", headers=JSON)).json() == {"name": "stu"}
        assert (await client.post("/api/student", headers=JSON)).json() == {"name": "stu"}
        assert (await client.post("/api/guest", headers=JSON)).status_code == 401
        # Another kind of user is a mistake in the routes, as with user(cls).
        assert (await client.post("/api/teacher", headers=JSON)).status_code == 500
