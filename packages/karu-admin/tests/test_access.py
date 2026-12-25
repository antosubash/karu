"""Who gets in, who doesn't, and what the sign-in does."""

from __future__ import annotations

import re

import pytest
from admin_app import PASSWORD, Browser, User, app_options
from karu import db
from karu.auth import Ability
from karu.session import MemorySessionStore, StartSession
from karu.testing.web import TestResponse
from sqlalchemy import delete, select, update

from karu_admin import AdminPackage, is_member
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


async def test_a_form_from_another_site_is_refused(client: Browser) -> None:
    await _user(client, admin=True)
    form = {"email": "ada@example.com", "password": PASSWORD}
    (await client.post("/admin/login", data=form)).assert_status(419)


async def test_other_users_get_no_further_than_the_door(client: Browser) -> None:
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
