"""A login belongs to one guard, ends when it should, and nothing brings it back."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncGenerator, Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from argon2.exceptions import VerificationError
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu import App, Options, Routes, inertia, orm
from karu._internal.clock import FrozenClock
from karu.auth import (
    Authenticate,
    LoggedIn,
    LoggedOut,
    ModelUsers,
    PasswordBroker,
    SessionGuard,
    create_password_reset_tokens_table,
    redirect_intended,
    set_current_user,
    signed_verification_url,
    user,
    verify_email_request,
    via_remember,
    with_user,
)
from karu.auth import id as auth_id
from karu.auth.social import GitHubProvider, OAuthConfig, OAuthError
from karu.auth.social.oauth import PENDING_LOGIN_SESSION_KEY
from karu.config import DatabaseConfig, read_testing_env
from karu.crypt import SecretStr, generate_key
from karu.db import DB, open_db
from karu.db.errors import DBError
from karu.db.tx import is_writer_forced
from karu.routing import Router
from karu.schema import Schema
from karu.session import (
    EncryptCookies,
    StartSession,
    create_sessions_table,
)
from karu.testing import TestClient
from karu.testing.services import require_postgres
from karu.web import (
    Request,
    Response,
    UnauthorizedError,
    abort,
    html,
    json_response,
    no_content,
)

JSON = {"Accept": "application/json"}
HTML = {"Accept": "text/html"}
PASSWORD = "correct-horse"
type Handler = Callable[[Request], Any]


class _Login:
    """What a user model does for logins, whichever kind of model it is."""

    id: Any
    email: Any
    password: Any
    remember_token_hash: Any
    email_verified_at: Any

    def auth_id(self) -> int:
        assert self.id is not None
        return self.id

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return self.remember_token_hash

    def set_remember_token(self, token: str | None) -> None:
        self.remember_token_hash = token

    def auth_email(self) -> str:
        return self.email

    def has_verified_email(self) -> bool:
        return self.email_verified_at is not None

    def mark_email_as_verified(self) -> None:
        self.email_verified_at = datetime.now().astimezone()


def _mapped_classes() -> dict[str, type[Any]]:
    class Base(orm.Model, DeclarativeBase):
        pass

    class Person(_Login, Base):
        __abstract__ = True

        id: Mapped[int] = mapped_column(primary_key=True, default=None)
        email: Mapped[str]
        password: Mapped[str] = mapped_column(info=orm.HIDDEN)
        remember_token_hash: Mapped[str | None] = mapped_column(default=None, info=orm.HIDDEN)
        email_verified_at: Mapped[datetime | None] = mapped_column(default=None)

    class Customer(Person):
        __tablename__ = "customers"

    class Admin(Person):
        __tablename__ = "admins"

    return {"Customer": Customer, "Admin": Admin}


MAPPED = _mapped_classes()
Customer: Any = MAPPED["Customer"]
Admin: Any = MAPPED["Admin"]


async def _create(cls: type[Any], values: dict[str, Any], *, db: DB) -> Any:
    async with db.session() as session:
        session.add(made := cls(**values))
    return made


class _Site:
    """A running app with one customer and one admin, both with id 1."""

    def __init__(self, client: TestClient, users: ModelUsers[Customer]) -> None:
        self.client = client
        self.users = users
        self.app = client.app

    async def customer(self) -> Customer:
        found = await self.users.find_by_id(1)
        assert found is not None
        return found

    async def login(self, *, remember: bool = False) -> None:
        """Log in on a new device."""
        self.client.clear_cookies()
        body = {"email": "ada@example.com", "password": PASSWORD, "remember": remember}
        (await self.client.post("/login", json=body)).assert_status(204)

    def cookies(self, name: str = "") -> str:
        """The browser's cookies as a header, to replay them the way a copied cookie would be."""
        return "; ".join(
            f"{key}={value}" for key, value in self.client.cookies.items() if name in key
        )

    async def status(self, path: str, cookies: str | None = None) -> int:
        """Request ``path``, from another device when ``cookies`` are given."""
        if cookies is None:
            return (await self.client.get(path, headers=JSON)).status_code
        self.client.clear_cookies()
        return (await self.client.get(path, headers={**JSON, "Cookie": cookies})).status_code


@contextlib.asynccontextmanager
async def _site(
    driver: str = "cookie",
    *,
    listeners: Sequence[Any] = (),
    handlers: dict[str, Handler] | None = None,
) -> AsyncGenerator[_Site]:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    schema = Schema(db)
    for table in ("customers", "admins"):
        await schema.create(
            table,
            lambda t: (
                t.id(),
                t.string("email").unique(),
                t.string("password"),
                t.string("remember_token_hash").nullable(),
                t.timestamp_tz("email_verified_at").nullable(),
            ),
        )
    await create_password_reset_tokens_table(schema)
    await create_sessions_table(schema)
    users = ModelUsers(Customer, remember_token_col="remember_token_hash", db=db)
    admins = SessionGuard(ModelUsers(Admin, remember_token_col="remember_token_hash", db=db))

    async def login(request: Request) -> Response:
        body = await request.json()
        found = await request.app.session_guard.attempt(request, **body)
        assert found is not None
        return no_content()

    async def me(request: Request) -> Response:
        del request
        return json_response({"type": type(user()).__name__, "id": auth_id()})

    async def logout(request: Request) -> Response:
        await request.app.session_guard.logout(request)
        return no_content()

    async def logout_here(request: Request) -> Response:
        await request.app.session_guard.logout_current_device(request)
        return no_content()

    async def logout_others(request: Request) -> Response:
        await request.app.session_guard.logout_other_devices(request, PASSWORD)
        return no_content()

    async def change_password(request: Request) -> Response:
        await request.app.session_guard.update_password(user(), "brand-new-password")
        return no_content()

    def signed_in(router: Router) -> None:
        router.get("/me", me)
        router.get("/pages/{slug}", me)
        router.post("/logout", logout)
        router.post("/logout-here", logout_here)
        router.post("/logout-others", logout_others)
        router.post("/change-password", change_password)

    def web(router: Router) -> None:
        router.post("/login", login)
        for path, handler in (handlers or {}).items():
            router.get(path, handler).name(path)
        router.middleware(Authenticate()).group(signed_in)
        router.middleware(Authenticate(admins)).get("/admin", me)
        router.middleware(Authenticate(), Authenticate(admins)).get("/admin/nested", me)

    env = {
        "APP_KEY": generate_key(),
        "SESSION_DRIVER": driver,
        "SESSION_SECURE_COOKIE": "false",
        "HASH_TIME_COST": "1",
        "HASH_MEMORY_COST": "8192",
        "HASH_PARALLELISM": "1",
    }
    options = Options(
        env=read_testing_env(env),
        db=db,
        users=users,
        routes=Routes(web=web),
        middleware=lambda stacks: stacks.web.append(EncryptCookies(), StartSession()),
        listeners=list(listeners),
    )
    try:
        async with TestClient(options) as client:
            hashed = await client.app.hasher.make(PASSWORD)
            await _create(Customer, {"email": "ada@example.com", "password": hashed}, db=db)
            await _create(Admin, {"email": "root@example.com", "password": hashed}, db=db)
            yield _Site(client, users)
    finally:
        await db.close()


def _serve_from_replica(monkeypatch: pytest.MonkeyPatch, site: _Site, stale: Customer) -> None:
    """Find ``stale`` unless the primary is asked, like a replica that lags behind."""
    find_by_id = site.users.find_by_id

    async def from_replica(user_id: int | str) -> Customer | None:
        if is_writer_forced(site.app.db.identity):
            return await find_by_id(user_id)
        return stale

    monkeypatch.setattr(site.users, "find_by_id", from_replica)


# --- who counts as logged in -----------------------------------------------------------------


@pytest.mark.parametrize("key", ["user_id", "_user_id"])
async def test_session_data_alone_logs_nobody_in(key: str) -> None:
    async def remember_pending_user(request: Request) -> Response:
        request.session.put(key, 1)
        return no_content()

    async with _site(handlers={"/pending": remember_pending_user}) as site:
        await site.status("/pending")
        assert await site.status("/me") == 401


@pytest.mark.parametrize("path", ["/admin", "/admin/nested"])
async def test_guard_refuses_a_login_for_another_type_of_user(path: str) -> None:
    async with _site() as site:
        await site.login(remember=True)
        assert await site.status(path) == 401
        assert await site.status("/me") == 200  # and the customer stays logged in
        assert await site.status(path, site.cookies("remember")) == 401


async def test_acting_as_only_passes_guards_for_that_type_of_user() -> None:
    async with _site() as site:
        with site.client.acting_as(await site.customer()):
            assert await site.status("/me") == 200
            assert await site.status("/admin") == 401
        with site.client.acting_as(1):
            assert await site.status("/admin") == 200


async def test_login_replaces_the_csrf_token() -> None:
    async def token(request: Request) -> Response:
        return json_response({"token": request.session.token()})

    async with _site(handlers={"/token": token}) as site:
        before = (await site.client.get("/token")).json()["token"]
        body = {"email": "ada@example.com", "password": PASSWORD}
        await site.client.post("/login", json=body)
        assert (await site.client.get("/token")).json()["token"] != before


# --- a login ends everywhere when the password changes -----------------------------------------


@pytest.mark.parametrize("driver", ["cookie", "memory", "database"])
@pytest.mark.parametrize("action", ["/logout-others", "/change-password"])
async def test_other_devices_are_logged_out_and_this_one_is_not(driver: str, action: str) -> None:
    async with _site(driver) as site:
        await site.login(remember=True)
        other = site.cookies()
        await site.login(remember=True)
        (await site.client.post(action)).assert_status(204)

        assert await site.status("/me") == 200
        remembered_here = site.cookies("remember")
        assert await site.status("/me", other) == 401
        assert await site.status("/me", remembered_here) == 200


async def test_replica_that_lags_behind_does_not_end_a_new_login(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _site("memory") as site:
        await site.login(remember=True)
        stale = await site.customer()
        (await site.client.post("/change-password")).assert_status(204)
        _serve_from_replica(monkeypatch, site, stale)
        assert await site.status("/me") == 200
        assert await site.status("/me", site.cookies("remember")) == 200


async def test_request_overlapping_a_password_change_does_not_replace_the_new_cookie() -> None:
    async with _site("memory") as site:
        await site.login()
        old = site.cookies()
        started, finish = asyncio.Event(), asyncio.Event()
        find_by_id = site.users.find_by_id

        async def slow(user_id: int | str) -> Customer | None:
            started.set()
            await finish.wait()
            return await find_by_id(user_id)

        site.users.find_by_id = slow
        poll = asyncio.create_task(site.client.get("/me", headers={**JSON, "Cookie": old}))
        await started.wait()
        site.users.find_by_id = find_by_id
        (await site.client.post("/change-password")).assert_status(204)
        finish.set()
        late = await poll
        assert late.status_code == 401
        assert "set-cookie" not in late.headers
        assert await site.status("/me") == 200


async def test_via_remember_stays_true_when_a_second_guard_checks_the_user() -> None:
    async def remembered(request: Request) -> Response:
        guard = SessionGuard(request.app.users)
        for _ in range(2):
            assert await guard.authenticate_request(request) is not None
        return json_response(via_remember())

    async with _site(handlers={"/remembered": remembered}) as site:
        await site.login(remember=True)
        cookie = site.cookies("remember")
        site.client.clear_cookies()
        response = await site.client.get("/remembered", headers={"Cookie": cookie})
        assert response.json() is True
        assert (await site.client.get("/remembered")).json() is False


@pytest.mark.parametrize("driver", ["cookie", "memory", "database"])
async def test_password_reset_ends_every_login(driver: str) -> None:
    async with _site(driver) as site:
        await site.login(remember=True)
        stolen = site.cookies()
        tokens: list[str] = []
        broker = PasswordBroker(
            site.app.db,
            site.users,
            site.app.hasher,
            on_send_reset=lambda _user, token, _url: tokens.append(token),
        )
        assert await broker.send_reset_link("ada@example.com")
        assert await broker.reset("ada@example.com", tokens[0], "brand-new-password")
        assert await site.status("/me", stolen) == 401


# --- logging out --------------------------------------------------------------------------------


@pytest.mark.parametrize("driver", ["memory", "file", "database"])
async def test_request_still_running_does_not_undo_logout(
    driver: str, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    started, finish = asyncio.Event(), asyncio.Event()

    async def slow(request: Request) -> Response:
        del request
        started.set()
        await finish.wait()
        return no_content()

    async with _site(driver, handlers={"/slow": slow}) as site:
        await site.login()
        old = site.cookies()
        running = asyncio.create_task(site.client.get("/slow"))
        await started.wait()
        (await site.client.post("/logout")).assert_status(204)
        finish.set()
        late = await running

        assert "set-cookie" not in late.headers
        assert await site.status("/me") == 401
        assert await site.status("/me", old) == 401


async def test_social_login_callback_does_not_undo_logout() -> None:
    provider = GitHubProvider(OAuthConfig("c", SecretStr("s"), "https://app.example.test/cb"))

    async def callback(request: Request) -> Response:
        request.session.put(
            PENDING_LOGIN_SESSION_KEY,
            {"provider": "github", "client_id": "c", "state": "s", "expires_at": time.time() + 60},
        )
        await request.app.db.table("sessions").delete()  # a logout in another tab
        with pytest.raises(OAuthError, match="has ended"):
            await provider.user(request)
        return no_content()

    async with _site("database", handlers={"/callback": callback}) as site:
        await site.login()
        old = site.cookies()
        assert await site.status("/callback?state=s") == 204
        assert await site.status("/me", old) == 401


async def test_logout_cancels_remember_cookies_of_a_user_bound_by_other_means() -> None:
    async def api_logout(request: Request) -> Response:
        set_current_user(await request.app.users.find_by_id(1))
        await request.app.session_guard.logout(request)
        return no_content()

    async with _site(handlers={"/api-logout": api_logout}) as site:
        await site.login(remember=True)
        laptop = site.cookies("remember")
        site.client.clear_cookies()
        assert await site.status("/api-logout") == 204
        assert await site.status("/me", laptop) == 401


async def test_logout_after_a_password_change_in_one_transaction_stays_logged_out() -> None:
    async def leave(request: Request) -> Response:
        guard = request.app.session_guard
        async with request.app.db.transaction():
            await guard.update_password(await guard.authenticate_request(request), "new-password")
            await guard.logout(request)
        return no_content()

    async with _site(handlers={"/leave": leave}) as site:
        await site.login(remember=True)
        assert await site.status("/leave") == 204
        assert await site.status("/me") == 401


async def test_password_change_that_is_rolled_back_keeps_the_login() -> None:
    async def change(request: Request) -> Response:
        guard = request.app.session_guard
        async with request.app.db.transaction():
            await guard.update_password(await guard.authenticate_request(request), "new-password")
            abort(422)

    async with _site(handlers={"/change": change}) as site:
        await site.login(remember=True)
        assert await site.status("/change") == 422
        assert await site.status("/me") == 200
        assert await site.status("/me", site.cookies("remember")) == 200


async def test_remember_me_keeps_the_token_that_the_primary_has(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _site() as site:
        stale = await site.customer()
        await site.login(remember=True)
        laptop = site.cookies("remember")

        async def from_replica(_email: str) -> Customer:
            return stale

        monkeypatch.setattr(site.users, "find_by_email", from_replica)
        await site.login(remember=True)
        assert await site.status("/me", site.cookies("remember")) == 200
        assert await site.status("/me", laptop) == 200


@pytest.mark.parametrize("driver", ["memory", "database"])
async def test_request_that_regenerates_the_session_does_not_undo_logout(driver: str) -> None:
    started, finish = asyncio.Event(), asyncio.Event()

    async def slow(request: Request) -> Response:
        request.session.regenerate()
        started.set()
        await finish.wait()
        return no_content()

    async with _site(driver, handlers={"/slow": slow}) as site:
        await site.login()
        running = asyncio.create_task(site.client.get("/slow"))
        await started.wait()
        (await site.client.post("/logout")).assert_status(204)
        finish.set()
        assert "set-cookie" not in (await running).headers
        assert await site.status("/me") == 401


@pytest.mark.parametrize("logout", ["/logout", "/logout-here"])
async def test_password_change_still_running_does_not_undo_logout(logout: str) -> None:
    started, finish = asyncio.Event(), asyncio.Event()

    async def change(request: Request) -> Response:
        guard = request.app.session_guard
        customer = await guard.authenticate_request(request)
        started.set()
        await finish.wait()
        await guard.update_password(customer, "new-password")
        return no_content()

    async with _site("memory", handlers={"/change": change}) as site:
        await site.login(remember=True)
        running = asyncio.create_task(site.client.get("/change"))
        await started.wait()
        (await site.client.post(logout)).assert_status(204)
        finish.set()
        assert "set-cookie" not in (await running).headers
        assert await site.status("/me") == 401


async def test_login_without_remember_forgets_the_previous_users_cookie() -> None:
    async with _site() as site:
        await site.login(remember=True)
        body = {"email": "ada@example.com", "password": PASSWORD}
        (await site.client.post("/login", json=body)).assert_status(204)
        assert site.cookies("remember") == ""


async def test_password_change_can_be_tried_again_after_a_rollback() -> None:
    async def change(request: Request) -> Response:
        guard = request.app.session_guard
        customer = await guard.authenticate_request(request)
        for error in (RuntimeError, None):
            with contextlib.suppress(RuntimeError):
                async with request.app.db.transaction():
                    await guard.update_password(customer, "new-password")
                    if error is not None:
                        raise error
        return no_content()

    async with _site(handlers={"/change": change}) as site:
        await site.login(remember=True)
        assert await site.status("/change") == 204
        assert await site.status("/me") == 200
        assert await site.status("/me", site.cookies("remember")) == 200


async def test_login_uses_the_stored_password_after_a_rolled_back_change() -> None:
    async def relogin(request: Request) -> Response:
        guard = request.app.session_guard
        customer = await request.app.users.find_by_id(1)
        with contextlib.suppress(RuntimeError):
            async with request.app.db.transaction():
                await guard.update_password(customer, "never-stored")
                raise RuntimeError
        await guard.login(request, customer, remember=True)
        await guard.update_password(customer, "new-password")
        return no_content()

    async with _site(handlers={"/relogin": relogin}) as site:
        assert await site.status("/relogin") == 204
        assert await site.status("/me") == 200
        assert await site.status("/me", site.cookies("remember")) == 200


@pytest.mark.parametrize("method", ["attempt", "validate"])
@pytest.mark.parametrize(("new_password", "logged_in"), [("new-password", False), (PASSWORD, True)])
async def test_password_replaced_during_a_login_is_checked_again(
    monkeypatch: pytest.MonkeyPatch, new_password: str, logged_in: bool, method: str
) -> None:
    async def log_in(request: Request) -> Response:
        guard = request.app.session_guard
        check = request.app.hasher.check

        async def reset_meanwhile(password: str, hashed: str) -> bool:
            monkeypatch.setattr(request.app.hasher, "check", check)  # only during the first check
            matches = await check(password, hashed)
            new_hash = await request.app.hasher.make(new_password)
            await request.app.users.update_password(await site.customer(), new_hash)
            return matches

        monkeypatch.setattr(request.app.hasher, "check", reset_meanwhile)
        found = None
        if request.query_params["method"] == "attempt":
            found = await guard.attempt(request, "ada@example.com", PASSWORD, remember=True)
            assert found is user()
        elif await guard.validate("ada@example.com", PASSWORD):
            found = True
        return json_response(found is not None)

    async with _site(handlers={"/slow-login": log_in}) as site:
        assert (await site.client.get(f"/slow-login?method={method}")).json() is logged_in
        assert await site.status("/me") == (200 if logged_in and method == "attempt" else 401)


async def test_replica_does_not_accept_a_replaced_password(monkeypatch: pytest.MonkeyPatch) -> None:
    async def check(request: Request) -> Response:
        guard = request.app.session_guard
        passwords = (PASSWORD, "new-password")
        return json_response([await guard.validate("ada@example.com", p) for p in passwords])

    async with _site(handlers={"/check": check}) as site:
        stale = await site.customer()
        find_by_email = site.users.find_by_email

        async def from_replica(email: str) -> Customer | None:
            return await find_by_email(email) if is_writer_forced(site.app.db.identity) else stale

        await site.app.session_guard.update_password(await site.customer(), "new-password")
        monkeypatch.setattr(site.users, "find_by_email", from_replica)
        assert (await site.client.get("/check")).json() == [False, True]


async def test_replica_does_not_bring_back_a_cancelled_remember_cookie(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _site() as site:
        await site.login(remember=True)
        phone = site.cookies("remember")
        _serve_from_replica(monkeypatch, site, await site.customer())
        (await site.client.post("/logout")).assert_status(204)
        assert await site.status("/me", phone) == 401


async def test_checking_the_user_after_logout_does_not_log_in_again() -> None:
    async def leave(request: Request) -> Response:
        guard = request.app.session_guard
        await guard.logout_current_device(request)
        assert await guard.authenticate_request(request) is None
        return no_content()

    async with _site(handlers={"/leave": leave}) as site:
        await site.login(remember=True)
        assert await site.status("/leave") == 204
        assert await site.status("/me") == 401


async def test_failing_logout_listener_is_reported_and_the_user_is_logged_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(_event: LoggedOut) -> None:
        raise RuntimeError("audit log is down")

    async with _site(listeners=[(LoggedOut, fail)]) as site:
        reported: list[BaseException] = []

        class _Reporter:
            async def report(self, exc: BaseException, **_context: Any) -> None:
                reported.append(exc)

        monkeypatch.setattr(site.app, "error_reporter", _Reporter())
        await site.login()
        (await site.client.post("/logout")).assert_status(204)
        assert await site.status("/me") == 401
        assert [str(exc) for exc in reported] == ["audit log is down"]


async def test_listener_can_refuse_a_login() -> None:
    suspend = True

    def suspended(_event: LoggedIn) -> None:
        if suspend:
            abort(403, "Suspended.")

    async def cart(request: Request) -> Response:
        items = request.session.get("cart")
        request.session.put("cart", "tea")
        return json_response(items)

    async with _site(listeners=[(LoggedIn, suspended)], handlers={"/cart": cart}) as site:
        await site.client.get("/cart")
        body = {"email": "ada@example.com", "password": PASSWORD, "remember": True}
        (await site.client.post("/login", json=body)).assert_status(403)
        assert (await site.client.get("/cart")).json() == "tea"
        assert await site.status("/me") == 401
        assert await site.status("/me", site.cookies("remember")) == 401

        suspend = False
        await site.login()
        await site.client.get("/cart")
        suspend = True
        (await site.client.post("/login", json=body)).assert_status(403)
        assert (await site.client.get("/cart")).json() is None  # it was the first user's


async def test_logout_cancels_remember_cookies_but_logout_here_keeps_other_devices() -> None:
    async with _site() as site:
        await site.login(remember=True)
        laptop = site.cookies("remember")
        await site.login(remember=True)
        phone = site.cookies("remember")

        (await site.client.post("/logout-here")).assert_status(204)
        assert await site.status("/me") == 401
        assert await site.status("/me", laptop) == 200

        await site.login()
        (await site.client.post("/logout")).assert_status(204)
        assert await site.status("/me", laptop) == 401
        assert await site.status("/me", phone) == 401


async def test_remember_cookie_expires_on_the_server_too() -> None:
    async with _site() as site:
        await site.login(remember=True)
        cookie = site.cookies("remember")
        site.client.travel(29 * 86400)
        assert await site.status("/me", cookie) == 200
        site.client.travel(2 * 86400)
        assert await site.status("/me", cookie) == 401


# --- users and passwords --------------------------------------------------------------------------


async def test_default_guard_hashes_without_a_request() -> None:
    async with _site() as site:
        guard = site.app.session_guard
        assert await guard.validate("ada@example.com", PASSWORD)
        await guard.update_password(await site.customer(), "brand-new-password")
        assert await guard.validate("ada@example.com", "brand-new-password")


async def test_other_devices_are_not_logged_out_with_a_password_that_was_replaced() -> None:
    async def logout_others(request: Request) -> Response:
        guard = request.app.session_guard
        assert await guard.authenticate_request(request) is not None
        other = await request.app.users.find_by_id(1)
        new_hash = await request.app.hasher.make("brand-new-password")
        await request.app.users.update_password(other, new_hash)
        await guard.logout_other_devices(request, PASSWORD)
        return no_content()

    async with _site(handlers={"/others": logout_others}) as site:
        await site.login()
        assert await site.status("/others") == 401
        stored = (await site.customer()).password
        assert await site.app.hasher.check("brand-new-password", stored)


async def test_change_password_requires_the_current_password() -> None:
    async def change(request: Request) -> Response:
        guard = request.app.session_guard
        customer = await guard.authenticate_request(request)
        with pytest.raises(UnauthorizedError, match="Current password is incorrect"):
            await guard.change_password(customer, "wrong", "new-password")
        await guard.change_password(customer, PASSWORD, "new-password")
        return no_content()

    async with _site(handlers={"/change": change}) as site:
        await site.login()
        assert await site.status("/change") == 204
        assert await site.status("/me") == 200
        stored = (await site.customer()).password
        assert await site.app.hasher.check("new-password", stored)


@pytest.mark.parametrize("change_password", [True, False])
async def test_password_reset_just_before_the_write_is_not_undone(
    monkeypatch: pytest.MonkeyPatch, change_password: bool
) -> None:
    async def logout_others(request: Request) -> Response:
        guard = request.app.session_guard
        customer = await guard.authenticate_request(request)
        update_password = site.users.update_password

        async def reset_first(customer: Customer, hashed: str, **options: Any) -> bool:
            new_hash = await request.app.hasher.make("brand-new-password")
            await update_password(await site.customer(), new_hash)
            return await update_password(customer, hashed, **options)

        monkeypatch.setattr(site.users, "update_password", reset_first)
        if change_password:
            await guard.change_password(customer, PASSWORD, "mine-now")
        else:
            await guard.logout_other_devices(request, PASSWORD)
        return no_content()

    async with _site(handlers={"/others": logout_others}) as site:
        await site.login()
        assert await site.status("/others") == 401
        stored = (await site.customer()).password
        assert await site.app.hasher.check("brand-new-password", stored)


@pytest.mark.parametrize("remember", [True, False])
async def test_password_update_right_after_login_respects_remember_me(remember: bool) -> None:
    async def login_and_rehash(request: Request) -> Response:
        guard = request.app.session_guard
        found = await guard.attempt(request, "ada@example.com", PASSWORD, remember=remember)
        await guard.update_password(found, PASSWORD)
        return no_content()

    async with _site(handlers={"/login-rehash": login_and_rehash}) as site:
        await site.login(remember=not remember)
        assert await site.status("/login-rehash") == 204
        assert await site.status("/me") == 200
        cookie = site.cookies("remember")
        assert bool(cookie) is remember
        assert await site.status("/me", cookie) == (200 if remember else 401)


async def test_guard_only_logs_in_the_class_its_provider_loads() -> None:
    async def login_admin(request: Request) -> Response:
        guard = request.app.session_guard
        admin: Any = await ModelUsers(Admin).find_by_id(1)
        for change in (guard.login(request, admin), guard.update_password(admin, "new")):
            with pytest.raises(TypeError, match="loads Customer, not Admin"):
                await change
        admin.id = 7
        with pytest.raises(UnauthorizedError):
            await guard.login(request, admin)
        return no_content()

    async with _site(handlers={"/login-admin": login_admin}) as site:
        assert await site.status("/login-admin") == 204
        assert await site.status("/me") == 401


async def test_remember_cookie_is_not_issued_for_a_user_who_did_not_log_in() -> None:
    async def change_other(request: Request) -> Response:
        guard, users = request.app.session_guard, request.app.users
        other = await _create(
            Customer, {"email": "bob@example.com", "password": "x"}, db=request.app.db
        )
        await guard.login(request, await users.find_by_id(1), remember=True)
        with with_user(other):
            await guard.update_password(other, "new-password")
        return no_content()

    async with _site(handlers={"/change-other": change_other}) as site:
        assert await site.status("/change-other") == 204
        cookie = site.cookies("remember")
        site.client.clear_cookies()
        response = await site.client.get("/me", headers={**JSON, "Cookie": cookie})
        assert response.json()["id"] == 1


async def test_id_of_another_key_type_is_not_found() -> None:
    async with _site() as site:
        assert await site.users.find_by_id("0b9e5c1e-uuid") is None
        system = {"id": -1, "email": "system@example.com", "password": "x"}
        await _create(Customer, system, db=site.app.db)
        assert await site.users.find_by_id(-1) is not None


async def test_provider_refuses_a_subclass_with_its_own_table() -> None:
    async with _site() as site:
        admin = await ModelUsers(Admin, db=site.app.db).find_by_id(1)
        assert admin is not None
        with pytest.raises(TypeError, match="stores Customer, not Admin"):
            await site.users.update_password(admin, "x")


async def test_user_can_be_checked_again_in_the_transaction_that_changes_the_password() -> None:
    async def change(request: Request) -> Response:
        guard = request.app.session_guard
        request.session.put("cart", [1])
        async with request.app.db.transaction():
            await guard.update_password(await guard.authenticate_request(request), "new-password")
            assert await guard.authenticate_request(request) is not None
        return json_response(request.session.get("cart"))

    async with _site(handlers={"/change": change}) as site:
        await site.login()
        assert (await site.client.get("/change")).json() == [1]
        assert await site.status("/me") == 200


async def test_provider_refuses_to_change_another_type_of_user() -> None:
    async with _site() as site:
        customer: Any = await site.customer()
        admins = ModelUsers(Admin, remember_token_col="remember_token_hash")
        for change in (
            admins.update_password(customer, "x"),
            admins.update_remember_token(customer, "x"),
            admins.mark_email_as_verified(customer),
        ):
            with pytest.raises(TypeError, match="stores Admin, not Customer"):
                await change


async def test_find_by_email_matches_the_address_as_typed_or_in_lower_case() -> None:
    async with _site() as site:
        await _create(Customer, {"email": "Bob@Example.com", "password": "x"}, db=site.app.db)
        for typed, stored in (
            ("Bob@Example.com", "Bob@Example.com"),
            (" ADA@example.com ", "ada@example.com"),
        ):
            found = await site.users.find_by_email(typed)
            assert found is not None and found.email == stored
        assert await site.users.find_by_email("bob@example.com") is None


async def test_impossible_passwords_cost_as_much_as_a_wrong_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _site() as site:
        hasher = site.app.hasher
        hashed = await hasher.make(PASSWORD)
        await hasher.dummy_check()
        runs: list[Any] = []
        original = hasher._run

        async def spy(fn: Any, *args: Any) -> Any:
            runs.append(fn)
            return await original(fn, *args)

        monkeypatch.setattr(hasher, "_run", spy)
        assert await hasher.check(PASSWORD, "$argon2id$v=19$m=65536") is False
        assert len(runs) == 2  # the damaged hash fails at once, then the dummy check
        for password, stored in (("wrong", hashed), ("x" * 1100, hashed), (PASSWORD, "")):
            runs.clear()
            assert await hasher.check(password, stored) is False
            assert len(runs) == 1, (password[:10], stored[:10])


async def test_damaged_argon2_hash_is_a_failed_login() -> None:
    async with _site() as site:
        hashed = await site.app.hasher.make(PASSWORD)
        for damaged in (
            hashed[:-20],
            hashed[:30],
            "$argon2id$",
            "$argon2id$v=19$m=1$x$y",
            hashed[:-1] + "é",
        ):
            assert await site.app.hasher.check(PASSWORD, damaged) is False


async def test_argon2_without_memory_is_an_error_not_a_wrong_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _site() as site:
        hashed = await site.app.hasher.make(PASSWORD)

        def fail(*_args: Any) -> bool:
            raise VerificationError("Memory allocation error")

        monkeypatch.setattr("argon2.PasswordHasher.verify", fail)
        with pytest.raises(VerificationError):
            await site.app.hasher.check(PASSWORD, hashed)


@pytest.fixture(params=["sqlite", "postgresql"])
async def reset_db(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncGenerator[DB]:
    """A database with ``reset_tokens``, where requests really run at the same time."""
    url = f"sqlite+aiosqlite:///{tmp_path / 'reset.db'}"
    if request.param == "postgresql":
        url = require_postgres()
    db = open_db(DatabaseConfig(url=SecretStr(url)))
    try:
        await Schema(db).drop_if_exists("reset_tokens")
        await create_password_reset_tokens_table(Schema(db), table="reset_tokens")
        yield db
        await Schema(db).drop_if_exists("reset_tokens")
    finally:
        await db.close()


async def test_an_address_gets_one_reset_link_a_minute(reset_db: DB) -> None:
    tokens: list[str] = []
    async with _site() as site:
        clock = FrozenClock(datetime(2026, 6, 1, tzinfo=UTC))

        def broker(**options: Any) -> PasswordBroker[Any]:
            return PasswordBroker(
                reset_db,
                site.users,
                site.app.hasher,
                table="reset_tokens",
                clock=clock,
                on_send_reset=lambda _user, token, _url: tokens.append(token),
                **options,
            )

        async def ask(times: int, **options: Any) -> list[bool]:
            email = "ada@example.com"
            return await asyncio.gather(
                *(broker(**options).send_reset_link(email) for _ in range(times))
            )

        assert sorted(await ask(6)) == [False] * 5 + [True]
        clock.travel(timedelta(seconds=59))
        assert await ask(1) == [False]
        assert len(tokens) == 1

        clock.travel(timedelta(seconds=1))
        assert sorted(await ask(6)) == [False] * 5 + [True]
        assert await ask(6, resend_seconds=0) == [True] * 6
        assert await reset_db.table("reset_tokens").count() == 1

        clock.travel(timedelta(seconds=30))
        assert await ask(2, resend_seconds=30) in ([True, False], [False, True])
        # A request that sends nothing keeps the link that was sent.
        assert await broker().reset("ada@example.com", tokens[-1], "brand-new-password")


async def test_a_reset_mail_that_fails_can_be_sent_again_at_once(reset_db: DB) -> None:
    tokens: list[str] = []

    def send(_user: Any, token: str, _url: str) -> None:
        tokens.append(token)
        if len(tokens) < 3:
            raise ConnectionError("the mail server's answer got lost")

    def no_route(_token: str) -> str:
        raise LookupError("no such route")

    async with _site() as site:
        email = "ada@example.com"
        broker = PasswordBroker(
            reset_db, site.users, site.app.hasher, table="reset_tokens", on_send_reset=send
        )
        with pytest.raises(LookupError):
            await broker.send_reset_link(email, no_route)
        with pytest.raises(ConnectionError):
            await broker.send_reset_link(email)
        assert await broker.reset(email, tokens[0], "brand-new-password")
        with pytest.raises(ConnectionError):
            await broker.send_reset_link(email)
        assert await broker.send_reset_link(email)
        assert not await broker.send_reset_link(email)


async def test_a_failed_reset_mail_reports_its_own_error(reset_db: DB) -> None:
    async def send(*_args: Any) -> None:
        await reset_db.table("no_such_table").insert({"id": 1})

    async with _site() as site:
        broker = PasswordBroker(
            reset_db, site.users, site.app.hasher, table="reset_tokens", on_send_reset=send
        )
        with pytest.raises(DBError, match="no_such_table"):
            async with reset_db.transaction():
                await broker.send_reset_link("ada@example.com")
        assert await reset_db.table("reset_tokens").count() == 0


async def test_verifying_an_email_is_stored() -> None:
    async def verify(request: Request) -> Response:
        found = await request.app.users.find_by_id(request.path_value("id"))
        return json_response({"changed": await verify_email_request(request, found)})

    async with _site(handlers={"/verify/{id}/{hash}": verify}) as site:
        customer = await site.customer()
        url = signed_verification_url(site.app, customer, "/verify/{id}/{hash}")
        (await site.client.get(url)).assert_ok().assert_json({"changed": True})
        assert (await site.customer()).has_verified_email()
        (await site.client.get(url)).assert_ok().assert_json({"changed": False})


async def test_reset_token_only_works_for_the_account_it_was_sent_to() -> None:
    async with _site() as site:
        for email in ("Bob@example.com", "bob@example.com"):
            await _create(Customer, {"email": email, "password": "x"}, db=site.app.db)
        tokens: list[str] = []
        broker = PasswordBroker(
            site.app.db,
            site.users,
            site.app.hasher,
            on_send_reset=lambda _user, token, _url: tokens.append(token),
        )
        await broker.send_reset_link("Bob@example.com")
        assert not await broker.reset("bob@example.com", tokens[0], "brand-new-password")
        assert await broker.reset("Bob@example.com", tokens[0], "brand-new-password")


async def test_account_without_a_password_is_a_failed_login() -> None:
    async with _site() as site:
        assert await site.app.hasher.check(PASSWORD, None) is False


async def test_password_field_can_be_named_differently_from_its_column() -> None:
    class Base(orm.Model, DeclarativeBase):
        pass

    class Account(Base):
        __tablename__ = "customers"

        id: Mapped[int] = mapped_column(primary_key=True, default=None)
        email: Mapped[str]
        password_hash: Mapped[str] = mapped_column("password", info=orm.HIDDEN)
        remember_token_hash: Mapped[str | None] = mapped_column(default=None)

        def auth_id(self) -> int:
            return self.id

        def auth_password(self) -> str:
            return self.password_hash

        def remember_token(self) -> str | None:
            return self.remember_token_hash

        def set_remember_token(self, token: str | None) -> None:
            self.remember_token_hash = token

    async with _site() as site:
        accounts = ModelUsers(Account, remember_token_col="remember_token_hash", db=site.app.db)
        account = await accounts.find_by_id(1)
        assert account is not None
        await accounts.update_password(account, "new-hash")
        assert account.auth_password() == "new-hash"


# --- coming back after login ------------------------------------------------------------------


async def test_guest_returns_to_a_non_ascii_page_after_login() -> None:
    async def back(request: Request) -> Response:
        return redirect_intended(request)

    async with _site(handlers={"/back": back}) as site:
        path = "/pages/%E6%97%A5%3F?next=%23"
        assert (await site.client.get(path, headers=HTML)).status_code == 302
        location = (await site.client.get("/back", headers=HTML)).headers["location"]
        assert location.endswith(path)


async def test_default_guard_works_after_the_app_is_started_again() -> None:
    options = Options(env=read_testing_env({"APP_KEY": generate_key()}), users=ModelUsers(Customer))
    app = App(options)
    for _ in range(2):
        async with TestClient(app):
            guard = app.session_guard
            assert not await guard.check_password(Customer(email="a", password=""), PASSWORD)


# --- pages in the browser's history -------------------------------------------------------------


async def _inertia_page(request: Request) -> Response:
    await request.app.session_guard.authenticate_request(request)
    return await inertia.render("Page", request=request)


async def _history(site: _Site, headers: dict[str, str] | None = None) -> set[str]:
    """What the next page tells the browser to do with its history."""
    sent = {"X-Inertia": "true", "Sec-Fetch-Site": "same-origin", **(headers or {})}
    page = (await site.client.get("/page", headers=sent)).json()
    return {name for name in ("encryptHistory", "clearHistory") if page.get(name)}


async def _delete_customer(site: _Site) -> None:
    await site.app.db.table("customers").where("id", 1).delete()


async def _replace_password(site: _Site) -> None:
    await site.users.update_password(await site.customer(), "another hash")


async def _lose_session(site: _Site) -> None:
    site.client.clear_cookies()


@pytest.mark.parametrize(
    "end",
    [
        lambda site: site.client.post("/logout"),
        lambda site: site.client.post("/logout-here"),
        _replace_password,
        _delete_customer,
        _lose_session,
    ],
)
async def test_history_is_encrypted_for_a_user_and_cleared_when_the_login_ends(end: Any) -> None:
    async with _site(handlers={"/page": _inertia_page}) as site:
        await _history(site)
        site.client.travel(60)
        assert await _history(site) == set()

        await site.login()
        assert await _history(site) == {"encryptHistory", "clearHistory"}
        assert await _history(site) == {"encryptHistory"}

        await end(site)
        # The browser may never apply these pages, so the next visit clears the history too.
        for unsure in ({"Purpose": "prefetch"}, {"X-Inertia-Partial-Component": "Page"}):
            assert await _history(site, unsure) == {"clearHistory"}
        assert await _history(site) == {"clearHistory"}
        # Nor this one, if the visitor clicked on before it arrived.
        assert await _history(site) == {"clearHistory"}
        if end is not _delete_customer:  # its session still names the user, who could come back
            site.client.travel(60)
            assert await _history(site) == set()


async def test_history_is_kept_by_pages_that_do_not_ask_who_is_signed_in() -> None:
    async def public(request: Request) -> Response:
        return await inertia.render("Public", request=request)

    async with _site(handlers={"/page": _inertia_page, "/public": public}) as site:
        await site.login()
        await _history(site)
        shown = await site.client.get("/public", headers={"X-Inertia": "true"})
        assert "clearHistory" not in shown.json()
        assert await _history(site) == {"encryptHistory"}


async def test_history_is_cleared_for_another_user_and_kept_for_the_same_one() -> None:
    async def switch(request: Request) -> Response:
        other = await request.app.users.find_by_email("bob@example.com")
        await request.app.session_guard.login(request, other)
        return no_content()

    async with _site(handlers={"/page": _inertia_page, "/switch": switch}) as site:
        await _create(Customer, {"email": "bob@example.com", "password": "x"}, db=site.app.db)
        await site.login()
        await _history(site)
        await site.client.post("/change-password")
        assert await _history(site) == {"encryptHistory"}
        await site.client.get("/switch")
        assert await _history(site) == {"encryptHistory", "clearHistory"}


async def test_an_app_can_clear_the_history_itself() -> None:
    async def clear(request: Request) -> Response:
        inertia.clear_history(request=request)
        return no_content()

    async with _site(handlers={"/page": _inertia_page, "/clear": clear}) as site:
        await site.login()
        await _history(site)
        await site.client.get("/clear")
        assert await _history(site) == {"encryptHistory", "clearHistory"}


async def test_history_is_only_encrypted_where_the_browser_can() -> None:
    async with _site(handlers={"/page": _inertia_page}) as site:
        await site.login()
        page = await site.client.get("/page", headers={"X-Inertia": "true"})
        assert "encryptHistory" not in page.json()


async def test_pages_of_a_signed_in_user_are_not_stored_by_the_browser() -> None:
    async def page(request: Request) -> Response:
        await request.app.session_guard.authenticate_request(request)
        own = request.query_params.get("cache")
        headers = {"Cache-Control": own} if own else None
        return html("<p>Hello</p>", headers=headers)

    async with _site(handlers={"/html": page}) as site:

        async def cache_control(path: str) -> str:
            return (await site.client.get(path)).headers.get("cache-control", "")

        assert "no-store" not in await cache_control("/html")
        await site.login()
        assert await cache_control("/html") == "no-store"
        assert await cache_control("/html?cache=private") == "no-store"  # as IdentifyVisitor() does
        assert await cache_control("/html?cache=private,max-age=60") == "private,max-age=60"
        assert "no-store" not in await cache_control("/me")
