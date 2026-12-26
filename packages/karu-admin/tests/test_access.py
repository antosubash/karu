"""Who gets in, who doesn't, and what the sign-in does."""

from __future__ import annotations

import re
from dataclasses import replace

import pytest
from admin_app import PASSWORD, Browser, User, app_options
from karu import Routes, db, orm
from karu.auth import Ability, Authenticate, ModelUsers
from karu.inertia import InertiaMiddleware
from karu.middleware import MiddlewareStacks
from karu.migrate import Migration
from karu.routing import Router
from karu.schema import Blueprint, Schema
from karu.session import EncryptCookies, MemorySessionStore, StartSession
from karu.testing.web import TestResponse
from karu.web import NotFoundError, Request, Response, html
from sqlalchemy import delete, select, update
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu_admin import AdminPackage, Resource, is_member
from karu_admin.access import add_member, members
from karu_admin.models import AdminMember


async def _user(client: Browser, email: str = "ada@example.com", *, admin: bool = False) -> User:
    user = User(name="Ada", email=email, password=await client.app.hasher.make(PASSWORD))
    async with db.session() as session:
        session.add(user)
    if admin:
        users = client.app.users
        assert users is not None
        await add_member(users, user, email)
    return user


async def _sign_in(client: Browser, email: str, password: str = PASSWORD) -> TestResponse:
    page = await client.get("/admin/login")
    token = re.search(r'name="_token" value="([^"]+)"', page.text)
    assert token is not None
    form = {"_token": token[1], "email": email, "password": password}
    return await client.post("/admin/login", data=form)


async def test_a_visitor_is_sent_to_the_sign_in(client: Browser) -> None:
    (await client.get("/admin")).assert_redirect("/admin/login")


async def test_an_admin_signs_in_and_out(client: Browser) -> None:
    await _user(client, admin=True)
    (await _sign_in(client, " Ada@Example.com ")).assert_redirect("/admin")
    page = (await client.get("/admin")).assert_ok().assert_see("Overview")
    (await client.get("/admin/login")).assert_redirect("/admin")
    token = re.search(r'name="_token" value="([^"]+)"', page.text)
    assert token is not None
    (await client.post("/admin/logout", data={"_token": token[1]})).assert_redirect("/admin/login")
    (await client.get("/admin")).assert_redirect("/admin/login")


async def test_the_app_sends_an_admin_on_to_the_page_they_wanted(client: Browser) -> None:
    await _user(client, admin=True)
    await client.get("/admin?from=mail")
    (await _sign_in(client, "ada@example.com")).assert_redirect("/admin?from=mail")


async def test_a_wrong_password_is_told_on_the_form(client: Browser) -> None:
    await _user(client, admin=True)
    (await _sign_in(client, "ada@example.com", "wrong")).assert_redirect("/admin/login")
    page = await client.get("/admin/login")
    page.assert_see_text("These credentials don't match an account.").assert_see("ada@example.com")
    page.assert_dont_see('value="wrong"')


async def test_guessing_is_throttled(client: Browser) -> None:
    await _user(client, admin=True)
    for _ in range(5):
        await _sign_in(client, "ada@example.com", "wrong")
    await _sign_in(client, "ada@example.com")
    (await client.get("/admin/login")).assert_see_text("Too many attempts.")
    (await client.get("/admin")).assert_redirect("/admin/login")


async def test_one_network_cannot_try_account_after_account(client: Browser) -> None:
    await _user(client, admin=True)
    for number in range(20):
        (await _sign_in(client, f"user{number}@example.com")).assert_redirect("/admin/login")
    (await _sign_in(client, "ada@example.com")).assert_status(429)
    (await client.get("/admin")).assert_redirect("/admin/login")


async def test_a_form_from_another_site_is_refused(client: Browser) -> None:
    await _user(client, admin=True)
    form = {"email": "ada@example.com", "password": PASSWORD}
    (await client.post("/admin/login", data=form)).assert_status(419)


async def test_an_expired_form_leads_back_to_it(client: Browser) -> None:
    form = {"email": "ada@example.com", "password": PASSWORD}
    came_from = {"referer": "http://localhost/admin/login"}
    page = await client.post("/admin/login", data=form, headers=came_from)
    page.assert_status(419).assert_see_text("Try again")
    page.assert_see('href="http://localhost/admin/login"')


async def test_other_users_get_no_further_than_the_door(client: Browser) -> None:
    await _user(client, "owner@example.com", admin=True)
    await _user(client)
    await _sign_in(client, "ada@example.com")
    page = (await client.get("/admin")).assert_forbidden()
    page.assert_see_text("No access").assert_see('action="/admin/logout"')


async def test_the_id_of_a_deleted_admin_opens_nothing(client: Browser) -> None:
    """SQLite gives the id of the last row to the next one."""
    admin = await _user(client, admin=True)
    async with db.session() as session:
        await session.execute(delete(User).where(User.id == admin.id))
        session.add(taker := User(name="Eve", email="eve@example.com", password="x"))
        await session.flush()
        await session.execute(update(User).where(User.id == taker.id).values(id=admin.id))
    async with db.session() as session:
        eve = await session.scalar(select(User).where(User.email == "eve@example.com"))
    assert eve is not None
    assert eve.id == admin.id
    client.acting_as(eve)
    (await client.get("/admin")).assert_forbidden()


async def test_a_new_account_like_the_deleted_one_opens_nothing(client: Browser) -> None:
    """Signing up with the address of a deleted admin can give the same id too."""
    admin = await _user(client, admin=True)
    async with db.session() as session:
        await session.execute(delete(User).where(User.id == admin.id))
    client.travel(60)
    taker = await _user(client)
    async with db.session() as session:
        await session.execute(update(User).where(User.id == taker.id).values(id=admin.id))
    async with db.session() as session:
        client.acting_as(await session.get_one(User, admin.id))
    (await client.get("/admin")).assert_forbidden()
    (await client.command().run("admin:grant", "ada@example.com")).assert_success()
    (await client.get("/admin")).assert_ok()


async def test_the_address_of_an_admin_opens_nothing_for_someone_else(client: Browser) -> None:
    admin = await _user(client, admin=True)
    async with db.session() as session:
        change = update(User).where(User.id == admin.id).values(email="new@example.com")
        await session.execute(change)
    taker = await _user(client)
    client.acting_as(taker)
    (await client.get("/admin")).assert_forbidden()


async def test_an_app_can_decide_itself() -> None:
    package = AdminPackage(can_enter=lambda user: user.email.endswith("@example.com"))
    async with Browser(app_options(package)) as client, client.refresh_database():
        client.acting_as(await _user(client))
        (await client.get("/admin")).assert_ok()
        client.acting_as(await _user(client, "eve@elsewhere.test"))
        (await client.get("/admin")).assert_forbidden()


async def test_an_ability_keeps_its_kind_of_user() -> None:
    package = AdminPackage(can_enter=Ability(lambda user: True, user_type=AdminMember))
    async with Browser(app_options(package)) as client, client.refresh_database():
        client.acting_as(await _user(client))
        (await client.get("/admin")).assert_forbidden()


@pytest.mark.parametrize(
    ("command", "rule"), [("admin:grant", False), ("admin:revoke", True)], ids=["grant", "revoke"]
)
async def test_the_commands_tell_when_the_app_decides_otherwise(command: str, rule: bool) -> None:
    package = AdminPackage(can_enter=lambda user: rule)
    async with Browser(app_options(package)) as client, client.refresh_database():
        await _user(client, admin=True)
        done = await client.command().run(command, "ada@example.com")
        assert done.exit_code == 1
        assert "the app's own can_enter still" in " ".join(done.output.split()).lower()


async def test_revoke_finds_who_changed_their_address() -> None:
    package = AdminPackage(can_enter=lambda user: user.name == "Ada")
    async with Browser(app_options(package)) as client, client.refresh_database():
        ada = await _user(client, admin=True)
        async with db.session() as session:
            change = update(User).where(User.id == ada.id).values(email="new@example.com")
            await session.execute(change)
        listed = await client.command().run("admin:members")
        assert "grant again" in " ".join(listed.output.split())
        done = await client.command().run("admin:revoke", "ada@example.com")
        assert done.exit_code == 1
        assert await members() == []


async def test_revoke_tells_of_someone_who_was_never_a_member() -> None:
    async with (
        Browser(app_options(AdminPackage(can_enter=lambda user: True))) as client,
        client.refresh_database(),
    ):
        await _user(client)
        done = await client.command().run("admin:revoke", "ada@example.com")
        assert "still lets" in " ".join(done.output.split())


async def test_an_app_can_add_to_the_rule() -> None:
    async def rule(user: User) -> bool:
        return user.name == "Ada" and await is_member(user)

    async with (
        Browser(app_options(AdminPackage(can_enter=rule))) as client,
        client.refresh_database(),
    ):
        client.acting_as(await _user(client))
        (await client.get("/admin")).assert_forbidden()
        (await client.command().run("admin:grant", "ada@example.com")).assert_success()
        (await client.get("/admin")).assert_ok()


async def test_the_panel_can_share_the_store_of_the_app() -> None:
    store = MemorySessionStore()
    package = AdminPackage(session=StartSession(store))
    async with Browser(app_options(package)) as client, client.refresh_database():
        await _user(client, admin=True)
        (await _sign_in(client, "ada@example.com")).assert_redirect("/admin")
        (await client.get("/admin")).assert_ok()


async def test_pages_are_neither_stored_nor_framed(client: Browser) -> None:
    client.acting_as(await _user(client, admin=True))
    for path in ("/admin", "/admin/login"):
        page = await client.get(path)
        page.assert_header("cache-control", "no-store").assert_header("x-frame-options", "DENY")
        assert "default-src 'self'" in page.headers["content-security-policy"]


async def test_the_panel_works_below_a_path() -> None:
    options = app_options(APP_URL="https://example.com/shop")
    async with Browser(options) as client:
        (await client.get("/admin")).assert_redirect("/shop/admin/login")


@pytest.mark.parametrize("command", ["admin:grant", "admin:revoke"])
async def test_commands_say_what_they_need(client: Browser, command: str) -> None:
    assert (await client.command().run(command)).exit_code == 2


async def test_grant_and_revoke(client: Browser) -> None:
    client.acting_as(await _user(client))
    nobody = await client.command().run("admin:members")
    assert "Nobody yet" in nobody.output
    for _ in range(2):  # the second time changes nothing
        (await client.command().run("admin:grant", "Ada@example.com")).assert_success()
    (await client.get("/admin")).assert_ok()
    listed = await client.command().run("admin:members")
    assert listed.output.lower().count("ada@example.com") == 1
    assert "+00:00" not in listed.output

    (await client.command().run("admin:revoke", "ada@example.com")).assert_success()
    (await client.get("/admin")).assert_forbidden()
    assert (await client.command().run("admin:revoke", "ada@example.com")).exit_code == 1


async def test_grant_creates_a_missing_account(client: Browser) -> None:
    answers = ("y", "Grace", PASSWORD, PASSWORD)
    done = await client.command().answer(*answers).run("admin:grant", "Grace@Example.com")
    done.assert_success()
    assert PASSWORD not in done.output
    (await _sign_in(client, "grace@example.com")).assert_redirect("/admin")
    (await client.get("/admin")).assert_ok()


@pytest.mark.parametrize("email", ["", "ada.example.com", "ada@", "Ada <new@example.com>", "ä@b.c"])
async def test_grant_creates_no_account_without_an_address(client: Browser, email: str) -> None:
    done = await client.command().run("admin:grant", email)
    assert done.exit_code == 1
    assert "is not an email address" in done.output
    async with db.session() as session:
        assert (await session.scalars(select(User))).all() == []


async def test_the_address_is_kept_as_the_account_has_it(client: Browser) -> None:
    ada = await _user(client)
    (await client.command().run("admin:grant", "ADA@example.com")).assert_success()
    assert [member.email for member in await members()] == ["ada@example.com"]
    async with db.session() as session:
        await session.execute(delete(User).where(User.id == ada.id))
    (await client.command().run("admin:revoke", "Ada@Example.com")).assert_success()
    assert await members() == []


@pytest.mark.parametrize(
    ("answers", "said"),
    [
        (("n",), "Nobody was let in"),
        (("y", ""), "Name is required"),
        (("y", "Grace", "short"), "at least 8 characters"),
        (("y", "Grace", PASSWORD, "different"), "not the same"),
    ],
)
async def test_grant_creates_no_half_made_account(
    client: Browser, answers: tuple[str, ...], said: str
) -> None:
    done = await client.command().answer(*answers).run("admin:grant", "grace@example.com")
    assert done.exit_code == 1
    assert said in " ".join(done.output.split())
    async with db.session() as session:
        assert (await session.scalars(select(User))).all() == []


@pytest.mark.parametrize("answers", [("banana",), ("",)], ids=["another-word", "empty"])
async def test_only_yes_creates_an_account(client: Browser, answers: tuple[str, ...]) -> None:
    done = await client.command().answer(*answers).run("admin:grant", "zed@example.com")
    assert done.exit_code == 1
    assert "Nobody was let in" in done.output
    async with db.session() as session:
        assert (await session.scalars(select(User))).all() == []


class Staffed(orm.Model, DeclarativeBase):
    """A base whose users say whether they are staff."""


class Worker(Staffed):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    email: Mapped[str]
    password: Mapped[str] = mapped_column(info=orm.HIDDEN)
    is_staff: Mapped[bool]
    name: Mapped[str] = mapped_column(default="")
    remember_token_hash: Mapped[str | None] = mapped_column(info=orm.HIDDEN, default=None)

    def auth_id(self) -> int:
        return self.id

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return self.remember_token_hash

    def set_remember_token(self, token: str | None) -> None:
        self.remember_token_hash = token


@pytest.mark.parametrize(("answer", "staff"), [("y", True), ("", False)])
async def test_grant_asks_yes_or_no_for_a_flag(answer: str, staff: bool) -> None:
    async def add_flag(schema: Schema) -> None:
        def column(t: Blueprint) -> None:
            t.boolean("is_staff").default(False)

        await schema.alter("users", column)

    options = replace(
        app_options(AdminPackage(), Migration(name="m2_staff", up=add_flag)),
        users=ModelUsers(Worker, remember_token_col="remember_token_hash"),
    )
    async with Browser(options) as client, client.refresh_database():
        answers = ("y", answer, PASSWORD, PASSWORD)
        done = await client.command().answer(*answers).run("admin:grant", "grace@example.com")
        done.assert_success()
        async with db.session() as session:
            assert [w.is_staff for w in await session.scalars(select(Worker))] == [staff]


async def test_unmatched_admin_paths_stay_in_admin_middleware_and_error_views() -> None:
    async def host_fallback(_request: Request) -> Response:
        raise NotFoundError("HOST FALLBACK")

    def web_routes(router: Router) -> None:
        router.fallback(host_fallback)

    def configure_middleware(stacks: MiddlewareStacks) -> None:
        stacks.web.append(EncryptCookies(), StartSession(), InertiaMiddleware(render_errors=True))

    options = replace(
        app_options(),
        routes=Routes(web=web_routes),
        middleware=configure_middleware,
    )
    async with Browser(options) as client, client.refresh_database():
        # Prove the host web fallback + Inertia error handler is active outside /admin.
        outside = await client.get("/outside-does-not-exist")
        outside.assert_not_found()
        outside.assert_dont_see("Back to the overview")

        # Guest hitting an unmatched /admin path is redirected to /admin/login, not host fallback.
        guest = await client.get("/admin/does-not-exist")
        guest.assert_redirect("/admin/login")
        guest.assert_header("cache-control", "no-store").assert_header("x-frame-options", "DENY")
        assert "default-src 'self'" in guest.headers["content-security-policy"]

        # Signed-in non-admin gets admin 403, not host fallback.
        client.acting_as(await _user(client, "viewer@example.com"))
        denied = await client.get("/admin/does-not-exist")
        denied.assert_forbidden().assert_see_text("No access")

        # Signed-in admin gets admin 404 view with admin strict CSP and Cache-Control: no-store.
        client.acting_as(await _user(client, "ada@example.com", admin=True))
        missing = await client.get("/admin/does-not-exist")
        missing.assert_not_found().assert_see_text("Back to the overview")
        missing.assert_dont_see("HOST FALLBACK")
        missing.assert_header("cache-control", "no-store").assert_header("x-frame-options", "DENY")
        assert "default-src 'self'" in missing.headers["content-security-policy"]


async def test_admin_login_ignores_foreign_intended_url_but_keeps_panel_intended_url() -> None:
    async def ok_page(_request: Request) -> Response:
        return html("<p>host</p>")

    def web_routes(router: Router) -> None:
        router.get("/login", ok_page).name("login")
        router.middleware(Authenticate(redirect_to="/login")).group(
            lambda r: (
                r.get("/dashboard", ok_page).name("dashboard"),
                r.get("/admin-other", ok_page).name("admin_other"),
            )
        )

    def configure_middleware(stacks: MiddlewareStacks) -> None:
        stacks.web.append(EncryptCookies(), StartSession())

    options = replace(
        app_options(AdminPackage(resources=(Resource(User),))),
        routes=Routes(web=web_routes),
        middleware=configure_middleware,
    )
    async with Browser(options) as client, client.refresh_database():
        await _user(client, admin=True)

        # Unauthenticated visit to host /dashboard sets session["url.intended"].
        (await client.get("/dashboard")).assert_redirect("/login")
        (await _sign_in(client, "ada@example.com")).assert_redirect("/admin")

        # Same for a host path that merely shares the "/admin" string prefix.
        page = (await client.get("/admin")).assert_ok()
        token = re.search(r'name="_token" value="([^"]+)"', page.text)
        assert token is not None
        (await client.post("/admin/logout", data={"_token": token[1]})).assert_redirect(
            "/admin/login"
        )
        (await client.get("/admin-other")).assert_redirect("/login")
        (await _sign_in(client, "ada@example.com")).assert_redirect("/admin")

        # Unauthenticated visit inside /admin still redirects back there after sign-in.
        page = (await client.get("/admin")).assert_ok()
        token = re.search(r'name="_token" value="([^"]+)"', page.text)
        assert token is not None
        (await client.post("/admin/logout", data={"_token": token[1]})).assert_redirect(
            "/admin/login"
        )
        (await client.get("/admin/data/users")).assert_redirect("/admin/login")
        (await _sign_in(client, "ada@example.com")).assert_redirect("/admin/data/users")


@pytest.mark.parametrize("evil", ["//evil.com/admin", "https://evil.com/admin"])
async def test_admin_login_rejects_external_intended_urls_end_to_end(evil: str) -> None:
    async def seed_intended(request: Request) -> Response:
        assert request.session is not None
        request.session.put("url.intended", evil)
        return html("<p>seeded</p>")

    def web_routes(router: Router) -> None:
        router.get("/seed", seed_intended).name("seed")

    def configure_middleware(stacks: MiddlewareStacks) -> None:
        stacks.web.append(EncryptCookies(), StartSession())

    options = replace(
        app_options(),
        routes=Routes(web=web_routes),
        middleware=configure_middleware,
    )
    async with Browser(options) as client, client.refresh_database():
        await _user(client, admin=True)
        (await client.get("/seed")).assert_ok()
        (await _sign_in(client, "ada@example.com")).assert_redirect("/admin")


async def test_panel_preserves_method_not_allowed_and_options() -> None:
    options = app_options(AdminPackage(resources=(Resource(User),)))
    async with Browser(options) as client, client.refresh_database():
        # Public POST-only /admin/logout returns 405 even for guests (no redirect to /admin/login).
        logout_get = await client.get("/admin/logout")
        logout_get.assert_status(405)
        assert "POST" in logout_get.headers["allow"]

        # Non-GET/HEAD wrong methods on panel routes return 405, never 419/302/404.
        users_post = await client.post("/admin/data/users")
        users_post.assert_status(405)
        assert "GET" in users_post.headers["allow"]

        login_delete = await client.delete("/admin/login")
        login_delete.assert_status(405)
        assert {"GET", "HEAD", "POST"} <= {
            m.strip() for m in login_delete.headers["allow"].split(",")
        }

        # OPTIONS returns 200 with Allow header.
        login_options = await client.options("/admin/login")
        login_options.assert_ok()
        assert {"GET", "HEAD", "POST", "OPTIONS"} <= {
            m.strip() for m in login_options.headers["allow"].split(",")
        }

        users_options = await client.options("/admin/data/users")
        users_options.assert_ok()
        assert {"GET", "HEAD", "OPTIONS"} <= {
            m.strip() for m in users_options.headers["allow"].split(",")
        }

        # Guest on a private POST-only route still redirects to /admin/login (no route oracle).
        (await client.get("/admin/data/users/restore/1")).assert_redirect("/admin/login")

        # Signed-in admin on a private POST-only route gets 405 with Allow and admin headers.
        client.acting_as(await _user(client, admin=True))
        delete_get = await client.get("/admin/data/users/restore/1")
        delete_get.assert_status(405).assert_see_text("Back to the overview")
        assert "POST" in delete_get.headers["allow"]
        delete_get.assert_header("cache-control", "no-store").assert_header(
            "x-frame-options", "DENY"
        )
        assert "default-src 'self'" in delete_get.headers["content-security-policy"]


@pytest.mark.parametrize(
    ("target", "base", "expected"),
    [
        ("http://localhost/admin", "/admin", True),
        ("http://localhost/admin?from=mail", "/admin", True),
        ("http://localhost/admin/data/users", "/admin", True),
        ("/back/office/jobs", "/back/office", True),
        ("/anything", "/", True),
        ("http://localhost/dashboard", "/admin", False),
        ("http://localhost/admin-other", "/admin", False),
        ("http://localhost/admin/../dashboard", "/admin", False),
        ("http://localhost/admin/%2e%2e/dashboard", "/admin", False),
        ("http://localhost/admin\\..\\dashboard", "/admin", False),
        ("//evil.com/admin", "/admin", False),
        ("javascript://localhost/admin", "/admin", False),
        ("http://[::1", "/admin", False),
        (None, "/admin", False),
    ],
)
def test_within_panel_checks_path_boundaries(target: object, base: str, expected: bool) -> None:
    from karu_admin.handlers.sessions import _within_panel

    assert _within_panel(target, base) is expected
