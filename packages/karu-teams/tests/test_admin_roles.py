"""The page about roles in the whole app in the admin panel, and how both are turned on."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import AsyncGenerator
from pathlib import Path

import pytest
from karu import App, Options, db
from karu.auth import allows
from karu.config import read_testing_env
from karu.testing import assert_translations_complete
from karu_admin import AdminPackage, anyone
from panel_app import history, open_panel
from teams_app import EDITOR, ROLES, STAFF, Browser, about, add_user
from teams_models import TEAM_ROLES, delete_user

import karu_teams
from karu_teams import Role, TeamsPackage, can, create_team, grant_role, roles_of
from karu_teams.access import find_grant, grants, revoke_grant
from karu_teams.admin import teams_pages

SOURCE = Path(karu_teams.__file__).parent
PAGE = "/admin/teams-roles"


@pytest.fixture
async def client(database: str) -> AsyncGenerator[Browser]:
    async with open_panel(database) as (browser, _boss):
        yield browser


async def test_the_page_lists_roles_that_count_and_that_do_not(client: Browser) -> None:
    ada, eve = await add_user(), await add_user("eve@example.com")
    for user, role in ((ada, "editor"), (ada, "owner"), (eve, "editor")):
        await grant_role(user, role)
    await delete_user(eve)
    await db.table("teams_roles").where("role", "owner").update({"role": "old"})
    shown = (await client.get(PAGE)).assert_ok()
    shown.assert_see_text_in_order(["boss@example.com", "Staff", "yes"])
    shown.assert_see_text_in_order([ada.email, "editor", "yes"])
    shown.assert_see_text_in_order(["old (the app has no such role)", "no, the app has no such"])
    shown.assert_see_text_in_order([eve.email, "editor", "no, there is no such account"])
    shown.assert_see('aria-current="page">People and roles</a>')


async def test_the_page_has_pages(client: Browser) -> None:
    ada = await add_user()
    await grant_role(ada, "staff")
    [_, one] = await db.table("teams_roles").order_by("id").get()
    values = {name: value for name, value in one.items() if name != "id"}
    for number in range(25):
        row = {**values, "user_id": f"9{number:03}", "email": f"p{number:02}@example.com"}
        await db.table("teams_roles").insert(row)
    first = (await client.get(PAGE)).assert_ok()
    first.assert_see_text("p22@").assert_dont_see("p23@").assert_see(f'href="{PAGE}?page=2"')
    second = (await client.get(f"{PAGE}?page=2")).assert_ok()
    second.assert_see_text("p24@").assert_dont_see("p22@").assert_dont_see('rel="next"')


async def test_a_role_is_given(client: Browser) -> None:
    ada = await add_user()
    (await client.get(f"{PAGE}/new")).assert_ok().assert_see('<option value="staff">Staff</option>')
    sent = {"email": "Ada@example.com", "role": "staff"}
    (await client.post(f"{PAGE}/new", data=sent)).assert_redirect(PAGE)
    (await client.get(PAGE)).assert_see_text("ada@example.com has the role Staff now")
    assert await roles_of(ada) == (STAFF,)
    await client.post(f"{PAGE}/new", data=sent)
    (await client.get(PAGE)).assert_see_text("had the role Staff already. Nothing changed.")
    assert await history() == [("Gave someone a role", "ada@example.com: staff", None)]
    shown = (await client.get("/admin/history")).assert_ok()
    shown.assert_see_text("People and roles ada@example.com: staff")


@pytest.mark.parametrize(
    ("email", "role", "problem"),
    [
        ("nobody@example.com", "staff", "No user has this email address"),
        ("ada@example.com", "viewer", "Choose a role from the list"),  # one inside a team
        ("ada@example.com", "\x00", "must not contain a NUL character"),
        ("", "staff", "email-problem"),
    ],
)
async def test_wrong_input_is_told_in_the_form(
    client: Browser, email: str, role: str, problem: str
) -> None:
    await add_user()
    await client.get(f"{PAGE}/new")
    sent = {"email": email, "role": role}
    (await client.post(f"{PAGE}/new", data=sent)).assert_redirect(f"{PAGE}/new")
    (await client.get(f"{PAGE}/new")).assert_see(problem)
    assert len(await grants()) == 1
    assert await history() == []


async def test_an_address_that_nobody_proved_must_be_confirmed(client: Browser) -> None:
    ada = await add_user(is_verified=False)
    await client.get(f"{PAGE}/new")
    sent = {"email": ada.email, "role": "editor"}
    (await client.post(f"{PAGE}/new", data=sent)).assert_redirect(f"{PAGE}/new")
    asked = await client.get(f"{PAGE}/new")
    asked.assert_see_text("never proved").assert_see('name="confirmed" value="ada@example.com"')
    assert await roles_of(ada) == ()
    (await client.post(f"{PAGE}/new", data={**sent, "confirmed": ada.email})).assert_redirect(PAGE)
    assert await roles_of(ada) == (EDITOR,)


async def test_a_role_is_taken_away_after_a_question(client: Browser) -> None:
    ada = await add_user()
    await grant_role(ada, "staff")
    await grant_role(ada, "editor")
    asked = await client.get(f"{PAGE}/show?user={ada.id}&role=staff")
    asked.assert_ok().assert_see_text("Their account stays").assert_dont_see("your own role")
    sent = await about(ada, role="staff")
    (await client.post(f"{PAGE}/remove", data=sent)).assert_redirect(PAGE)
    (await client.get(PAGE)).assert_see_text("ada@example.com no longer has the role Staff")
    assert await roles_of(ada) == (EDITOR,)
    assert await history() == [("Took a role away", "ada@example.com: staff", None)]
    (await client.post(f"{PAGE}/remove", data=sent)).assert_not_found()


async def test_a_role_that_does_not_count_can_go_too(client: Browser) -> None:
    eve = await add_user("eve@example.com")
    await grant_role(eve, "editor")
    await delete_user(eve)
    await db.table("teams_roles").where("role", "editor").update({"role": "old"})
    asked = await client.get(f"{PAGE}/show?user={eve.id}&role=old")
    asked.assert_ok().assert_see_text("no, the app has no such role").assert_see_text(eve.email)
    sent = await about(eve, role="old")
    (await client.post(f"{PAGE}/remove", data=sent)).assert_redirect(PAGE)
    assert [grant.role for grant in await grants()] == ["staff"]


async def test_whoever_takes_their_own_role_is_warned(database: str) -> None:
    async with open_panel(database) as (client, boss):
        asked = await client.get(f"{PAGE}/show?user={boss.id}&role=staff")
        asked.assert_ok().assert_see_text("This is your own role")
        sent = await about(boss, role="staff")
        (await client.post(f"{PAGE}/remove", data=sent)).assert_redirect("/admin")
        (await client.get("/admin")).assert_ok().assert_see_text("no longer has the role Staff")
        (await client.get(PAGE)).assert_forbidden()


async def test_what_is_not_there_is_not_found(client: Browser) -> None:
    ada = await add_user()
    await grant_role(ada, "editor")
    asked = (f"?user={ada.id}&role=staff", "?user=999&role=editor", "")
    for query in asked:
        (await client.get(f"{PAGE}/show{query}")).assert_not_found()
    (await client.get(f"{PAGE}/show?user=%00&role=%00")).assert_status(400)
    sent = await about(ada, role="staff")
    (await client.post(f"{PAGE}/remove", data=sent)).assert_not_found()
    assert len(await grants()) == 2


async def test_a_role_that_went_to_someone_else_meanwhile_stays(client: Browser) -> None:
    """SQLite can give the id of a deleted account to the next one, after the page was shown."""
    ada = await add_user()
    await grant_role(ada, "editor")
    shown = await client.get(f"{PAGE}/show?user={ada.id}&role=editor")
    sent = await about(ada, role="editor")
    shown.assert_see(f'name="since" value="{sent["since"]}"')
    await db.table("teams_roles").where("role", "editor").update({"account_created_at": "later"})
    (await client.post(f"{PAGE}/remove", data=sent)).assert_not_found()
    assert len(await grants()) == 2


async def test_a_role_without_the_time_of_the_account_can_go(client: Browser) -> None:
    ada = await add_user()
    await grant_role(ada, "editor")
    await db.table("teams_roles").where("role", "editor").update({"account_created_at": None})
    shown = await client.get(f"{PAGE}/show?user={ada.id}&role=editor")
    shown.assert_see('name="since" value=""')
    sent = {"user": str(ada.id), "since": "", "role": "editor"}
    (await client.post(f"{PAGE}/remove", data=sent)).assert_redirect(PAGE)
    assert len(await grants()) == 1


async def test_a_grant_of_someone_else_by_now_stays(client: Browser) -> None:
    ada = await add_user()
    await grant_role(ada, "editor")
    old = await find_grant(str(ada.id), "editor")
    assert old is not None
    await (
        db.table("teams_roles")
        .where("role", "editor")
        .update({"account_created_at": "2001-01-01T00:00:00+00:00"})
    )
    assert not await revoke_grant(old)
    await db.table("teams_roles").where("role", "editor").update({"account_created_at": None})
    stored = await find_grant(str(ada.id), "editor")
    assert stored is not None
    assert await revoke_grant(stored)


async def test_only_operators_see_the_page(client: Browser) -> None:
    ada = await add_user()
    await grant_role(ada, "editor")
    client.acting_as(ada)
    (await client.get("/admin")).assert_ok().assert_dont_see(PAGE)
    for path in (PAGE, f"{PAGE}/new", f"{PAGE}/show?user={ada.id}&role=editor"):
        (await client.get(path)).assert_forbidden()
    sent = await about(ada, role="staff", email=ada.email)
    for path in (f"{PAGE}/new", f"{PAGE}/remove"):
        (await client.post(path, data=sent)).assert_forbidden()
    assert await roles_of(ada) == (EDITOR,)
    assert not await allows(can("app:operate"), user=ada)


async def test_an_app_with_roles_only(database: str) -> None:
    panel = AdminPackage(
        pages=teams_pages(teams=False), can_enter=anyone, can_operate=can("app:operate")
    )
    async with open_panel(database, TeamsPackage(roles=ROLES), panel) as (client, _):
        (await client.get("/admin")).assert_see(f'href="{PAGE}"').assert_dont_see('"/admin/teams"')
        (await client.get(PAGE)).assert_ok().assert_see_text("Give someone a role")
        (await client.get("/admin/teams")).assert_not_found()


@pytest.mark.parametrize("leaves_out", [True, False])
async def test_an_app_with_teams_only(database: str, leaves_out: bool) -> None:
    pages = teams_pages(roles=not leaves_out)
    panel = AdminPackage(pages=pages, can_enter=anyone, can_operate=anyone)
    async with open_panel(database, TeamsPackage(team_roles=TEAM_ROLES), panel) as (client, boss):
        team = await create_team(boss, "Acme")
        (await client.get("/admin/teams")).assert_ok().assert_see_text(team.slug)
        (await client.get(f"/admin/teams/{team.slug}")).assert_ok()
        shown = await client.get(PAGE)
        if leaves_out:
            shown.assert_not_found()
        else:
            shown.assert_ok().assert_see_text("The app defines no roles that you could give")


async def test_the_pages_are_translated(database: str) -> None:
    from dataclasses import replace

    from panel_app import panel_options

    options = replace(
        panel_options(DB_URL=database),
        configure=lambda cfg, _: replace(cfg, app=replace(cfg.app, locale="es")),
    )
    async with Browser(options) as client, client.refresh_database():
        boss = await add_user("boss@example.com")
        await grant_role(boss, "staff")
        client.acting_as(boss)
        with client.without_csrf():
            team = await create_team(boss, "Acme")
            ada = await add_user()
            await client.post(f"{PAGE}/new", data={"email": ada.email, "role": "staff"})
            shown = (await client.get(PAGE)).assert_ok()
            for words in ("Personas y roles", "tiene ahora el rol", "sí", "Dar un rol a alguien"):
                shown.assert_see_text(words)
            (await client.get(f"/admin/teams/{team.slug}")).assert_see_text("Propietario")
            (await client.get("/admin/history")).assert_see_text("Dio un rol a alguien")


def test_every_text_is_translated() -> None:
    options = Options(
        env=read_testing_env(),
        base_path=SOURCE,
        locales_path=str(SOURCE / "locales"),
        views_path=str(SOURCE / "views"),
    )
    assert_translations_complete(App(options))


def test_the_package_works_without_the_admin_panel() -> None:
    code = """
import sys
sys.modules["karu_admin"] = None  # as if it weren't installed
import karu_teams
try:
    import karu_teams.admin
except ImportError as exc:
    print(exc)
"""
    # A process of its own, because this one has imported the panel already.
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], capture_output=True, text=True, check=True, timeout=60
    )
    assert "uv add karu-admin" in done.stdout


async def test_the_app_says_what_its_roles_may_do(database: str) -> None:
    described = Role("staff", "app:operate", description="Refunds orders.")
    async with open_panel(database, TeamsPackage(roles=(described, EDITOR))) as (client, _):
        page = (await client.get(f"{PAGE}/new")).assert_ok()
    page.assert_see_text("staff: Refunds orders.").assert_dont_see("editor:</strong>")


async def test_roles_without_a_description_have_no_lines(client: Browser) -> None:
    page = (await client.get(f"{PAGE}/new")).assert_ok()
    page.assert_dont_see("role-about")
