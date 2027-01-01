"""The pages with someone's teams, and the settings of one."""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest
from karu import StartupError, db
from karu.routing import Router
from karu.session import EncryptCookies, StartSession, ValidateCSRFToken
from karu.web import Request, Response, html
from member_app import PAGES, filled_team, open_pages, outsider, send
from teams_app import Browser, add_user, app_options
from teams_models import TEAM_ROLES, add_project, delete_user, forget_created_at, routes

from karu_teams import (
    TeamsPackage,
    change_role,
    create_team,
    is_member,
    members_of,
    no_one,
    team_role,
    teams_of,
)
from karu_teams.package import _checked_home


@pytest.fixture
async def client(database: str) -> AsyncGenerator[Browser]:
    async with open_pages(database) as browser:
        yield browser


async def test_someone_sees_only_their_own_teams(client: Browser) -> None:
    team, users = await filled_team()
    otto = await outsider()
    await create_team(otto, "Two")
    with client.acting_as(users["mia"]):
        listed = (await client.get("/teams")).assert_ok()
    listed.assert_see(f'href="/teams/{team.slug}/members"').assert_dont_see("Two")
    listed.assert_header("cache-control", "no-store")


async def test_who_makes_a_team_owns_it(client: Browser) -> None:
    user = await add_user()
    with client.acting_as(user):
        (await client.get("/teams")).assert_see_text("You aren't in a team yet")
        made = await send(client, "/teams/new", "/teams/new", name="  Blue   Sky ")
    made.assert_ok().assert_see_text("The team Blue Sky is ready.")
    (mine,) = await teams_of(user)
    assert (mine.team.name, mine.role and mine.role.name) == ("Blue Sky", "owner")


@pytest.mark.parametrize(
    "name", ["", "   ", "\x00", "\x1c", "\u200b\u202e", "\u200d", "\u3164\ufe0f", "x" * 101]
)
async def test_a_wrong_name_is_told_in_the_form(client: Browser, name: str) -> None:
    team, users = await filled_team()
    with client.acting_as(users["olga"]):
        for page in ("/teams/new", f"/teams/{team.slug}/settings"):
            answer = (await send(client, page, page, name=name)).assert_ok()
            answer.assert_see('aria-invalid="true" aria-describedby="name-problem"')
    assert [one.team.name for one in await teams_of(users["olga"])] == ["One"]


async def test_markup_in_a_name_is_only_text(client: Browser) -> None:
    user = await add_user()
    with client.acting_as(user):
        made = await send(client, "/teams/new", "/teams/new", name="<b>x</b>")
        made.assert_ok().assert_dont_see("<b>x</b>")
        (await client.get("/teams")).assert_dont_see("<b>x</b>").assert_see("&lt;b&gt;")


async def test_an_unverified_user_makes_no_team(client: Browser) -> None:
    user = await add_user(is_verified=False)
    with client.acting_as(user):
        listed = await client.get("/teams")
        listed.assert_see('href="/verify-email"').assert_dont_see("/teams/new")
        (await client.get("/teams/new")).assert_forbidden()
        with client.without_csrf():
            (await client.post("/teams/new", data={"name": "Mine"})).assert_forbidden()
    assert await teams_of(user) == ()


async def test_an_app_can_let_nobody_make_teams(database: str) -> None:
    package = TeamsPackage(team_roles=TEAM_ROLES, can_create=no_one)
    async with open_pages(database, package) as client:
        user = await add_user()
        with client.acting_as(user), client.without_csrf():
            (await client.get("/teams")).assert_ok().assert_dont_see("/teams/new")
            (await client.post("/teams/new", data={"name": "Mine"})).assert_forbidden()
        assert await teams_of(user) == ()


async def test_an_account_that_cannot_own_a_team_is_told(client: Browser) -> None:
    user = await add_user()
    await forget_created_at(user)
    with client.acting_as(user):
        answer = await send(client, "/teams/new", "/teams/new", name="Blue")
    answer.assert_ok().assert_see_text("Your account can't join or own a team yet")
    assert await db.table("teams").count() == 0


async def test_an_account_that_is_deleted_meanwhile_makes_no_team(client: Browser) -> None:
    user = await add_user()
    with client.acting_as(user), client.without_csrf():
        await delete_user(user)
        (await client.post("/teams/new", data={"name": "Blue"})).assert_redirect()
    assert await db.table("teams").count() == 0


@pytest.mark.parametrize("home", ["/{team}", "/{team}/projects", "/teams/{team}/projects", "/"])
def test_a_home_can_begin_with_the_team(home: str) -> None:
    assert _checked_home(home) == home


async def test_the_app_says_where_people_go(database: str) -> None:
    package = TeamsPackage(team_roles=TEAM_ROLES, home="/teams/{team}/projects")
    async with open_pages(database, package) as client:
        user = await add_user()
        with client.acting_as(user):
            made = await send(client, "/teams/new", "/teams/new", name="Blue")
            assert made.json() == {"team": "Blue", "projects": []}
            (mine,) = await teams_of(user)
            home = f'href="/teams/{mine.team.slug}/projects"'
            for page in ("/teams", f"/teams/{mine.team.slug}/members"):
                (await client.get(page)).assert_see(home)


async def test_the_app_adds_its_links_and_names_its_tab(database: str) -> None:
    package = TeamsPackage(
        team_roles=TEAM_ROLES,
        home="/teams/{team}/projects",
        home_label="Projects",
        links=(("Notifications", "/notifications"),),
    )
    async with open_pages(database, package) as client:
        user = await add_user()
        with client.acting_as(user):
            await send(client, "/teams/new", "/teams/new", name="Blue")
            (mine,) = await teams_of(user)
            page = await client.get(f"/teams/{mine.team.slug}/members")
            page.assert_see('href="/notifications">Notifications</a>')
            page.assert_see(">Projects</a>").assert_dont_see(">Overview</a>")


@pytest.mark.parametrize("path", ["notifications", "//elsewhere.example", "https://a.example"])
async def test_a_link_is_a_path_of_the_app(path: str) -> None:
    with pytest.raises(StartupError, match="takes paths of the app"):
        async with Browser(app_options(TeamsPackage(links=(("Out", path),)))):
            pass


PAGES_OF_A_TEAM = (
    "members",
    "members/edit?user=1",
    "invitations/new",
    "settings",
    "settings/delete",
    "settings/leave",
)
FORMS_OF_A_TEAM = (
    "members/edit",
    "members/remove",
    "invitations/new",
    "invitations/01/resend",
    "invitations/01/cancel",
    "settings",
    "settings/delete",
    "settings/leave",
)


async def test_guests_log_in_and_outsiders_find_nothing(client: Browser) -> None:
    team, _users = await filled_team()
    otto = await outsider()
    before = await members_of(team)
    with client.without_csrf():
        for path in ("/teams", "/teams/new", *(f"/teams/{team.slug}/{p}" for p in PAGES_OF_A_TEAM)):
            (await client.get(path)).assert_redirect("/login")
        for path in FORMS_OF_A_TEAM:
            (await client.post(f"/teams/{team.slug}/{path}", data={})).assert_redirect("/login")
        with client.acting_as(otto):
            for slug, status in ((team.slug, 404), ("nothing-12345678", 404), ("%00", 400)):
                for path in PAGES_OF_A_TEAM:
                    (await client.get(f"/teams/{slug}/{path}")).assert_status(status)
                for path in FORMS_OF_A_TEAM:
                    sent = {"user": "1", "role": "owner", "name": "x", "email": "o@example.com"}
                    answer = await client.post(f"/teams/{slug}/{path}", data=sent)
                    answer.assert_status(status)
    assert [m.role for m in await members_of(team)] == [m.role for m in before]


async def test_every_form_needs_its_token(client: Browser) -> None:
    team, users = await filled_team()
    with client.acting_as(users["olga"]):
        await client.get("/teams")
        paths = [f"/teams/{team.slug}/{path}" for path in FORMS_OF_A_TEAM]
        for path in ("/teams/new", "/join", "/join/decline", "/join/sign-out", *paths):
            (await client.post(path, data={"name": "x"})).assert_status(419)
    assert len(await members_of(team)) == 4


async def test_only_an_owner_renames_and_deletes(client: Browser) -> None:
    team, users = await filled_team()
    settings = f"/teams/{team.slug}/settings"
    for name in ("ada", "mia", "vera"):
        with client.acting_as(users[name]), client.without_csrf():
            page = (await client.get(settings)).assert_ok()
            page.assert_dont_see('id="name"').assert_dont_see("/settings/delete")
            (await client.get(f"{settings}/delete")).assert_forbidden()
            (await client.post(settings, data={"name": "Mine"})).assert_forbidden()
            (await client.post(f"{settings}/delete")).assert_forbidden()
    with client.acting_as(users["olga"]):
        renamed = await send(client, settings, settings, name="Blue")
        renamed.assert_ok().assert_see_text("The team was saved.").assert_see("<h1>Blue</h1>")
        gone = await send(client, f"{settings}/delete", f"{settings}/delete")
        gone.assert_ok().assert_see_text("The team Blue is deleted.")
        (await client.get(settings)).assert_not_found()
    assert await teams_of(users["mia"]) == ()


async def test_a_team_with_records_stays(client: Browser) -> None:
    team, users = await filled_team()
    await add_project(team, "Roof")
    path = f"/teams/{team.slug}/settings/delete"
    with client.acting_as(users["olga"]):
        (await send(client, path, path)).assert_ok().assert_see_text("still has records")
    assert len(await members_of(team)) == 4


async def test_everyone_can_leave_but_the_last_owner(client: Browser) -> None:
    team, users = await filled_team()
    path = f"/teams/{team.slug}/settings/leave"
    for name in ("ada", "vera"):
        with client.acting_as(users[name]):
            left = await send(client, path, path)
            left.assert_ok().assert_see_text("You left the team One.")
        assert not await is_member(team, users[name])
    with client.acting_as(users["olga"]):
        (await send(client, path, path)).assert_ok().assert_see_text("You are the only owner")
        assert await is_member(team, users["olga"])
        await change_role(team, users["mia"], "owner")
        (await send(client, path, path)).assert_ok().assert_see_text("You left")
    role = await team_role(team, users["mia"])
    assert role is not None and role.name == "owner"


async def test_a_react_app_loads_the_pages_in_full(client: Browser) -> None:
    """Its login follows the redirect itself, and could not show plain HTML."""
    user = await add_user()
    visit = {"x-inertia": "true", "accept": "text/html, application/xhtml+xml"}
    (await client.get("/teams", headers=visit)).assert_redirect("/login")
    with client.acting_as(user):
        made = await send(client, "/teams/new", "/teams/new", name="Blue")
        made.assert_ok()
        with client.without_csrf():
            sent = await client.post("/teams/new", data={"name": "Red"}, headers=visit)
        address = sent.assert_status(303).headers["location"]
        answer = (await client.get(address, headers=visit)).assert_status(409)
        assert answer.headers["x-inertia-location"].endswith(address)
        (await client.get(address)).assert_ok().assert_see_text("The team Red is ready.")


async def test_the_pages_have_nothing_that_a_content_policy_blocks(client: Browser) -> None:
    team, users = await filled_team()
    with client.acting_as(users["olga"]):
        for path in ("/teams", "/teams/new", *(f"/teams/{team.slug}/{p}" for p in PAGES_OF_A_TEAM)):
            page = (await client.get(path)).assert_ok()
            page.assert_dont_see("<script").assert_dont_see("<style").assert_dont_see("style=")
            assert "onclick" not in page.text


def test_the_pages_are_on_by_default() -> None:
    assert PAGES.pages


async def test_the_header_has_the_menu_of_the_app(client: Browser) -> None:
    team, users = await filled_team()
    with client.acting_as(users["mia"]):
        page = (await client.get(f"/teams/{team.slug}/members")).assert_ok()
    page.assert_see('href="/dashboard"').assert_see('action="/logout"')
    page.assert_see('name="_method" value="DELETE"')


async def test_an_app_without_these_routes_gets_no_menu_of_them(database: str) -> None:
    async with open_pages(database, has_login=False) as client:
        user = await add_user()
        with client.acting_as(user):
            page = (await client.get("/teams")).assert_ok()
        page.assert_dont_see("/logout").assert_dont_see("/dashboard")


async def test_a_route_that_needs_a_value_gets_no_link(database: str) -> None:
    def app_routes(router: Router) -> None:
        web = router.middleware(EncryptCookies(), StartSession(), ValidateCSRFToken())
        web.group(routes)
        web.get("/orgs/{org}/dashboard", _empty).name("dashboard")
        web.delete("/{locale}/logout", _empty).name("logout")

    async with open_pages(database, has_login=False, more_routes=app_routes) as client:
        user = await add_user()
        with client.acting_as(user):
            page = (await client.get("/teams")).assert_ok()
        page.assert_dont_see("logout").assert_dont_see("dashboard")


async def _empty(_request: Request) -> Response:
    return html("")


async def test_the_only_owner_is_not_offered_to_leave(client: Browser) -> None:
    team, users = await filled_team()
    settings = f"/teams/{team.slug}/settings"
    with client.acting_as(users["olga"]):
        (await client.get(settings)).assert_dont_see(f"{settings}/leave").assert_see_text(
            "You are the only owner, so you can't leave."
        )
        (await client.get(f"{settings}/leave")).assert_see_text("so you can't leave")
        await change_role(team, users["mia"], "owner")
        (await client.get(settings)).assert_see(f"{settings}/leave")
        (await client.get(f"{settings}/leave")).assert_dont_see("so you can't leave")


async def test_who_deletes_a_team_reads_what_can_stop_it(client: Browser) -> None:
    team, users = await filled_team()
    with client.acting_as(users["olga"]):
        page = await client.get(f"/teams/{team.slug}/settings/delete")
    page.assert_see_text("keep it from being deleted")


async def test_team_pages_emit_clickjacking_and_csp_headers(client: Browser) -> None:
    _, users = await filled_team()
    with client.acting_as(users["olga"]):
        page = (await client.get("/teams")).assert_ok()
    assert page.headers.get("x-frame-options") == "DENY"
    csp = page.headers.get("content-security-policy") or ""
    assert "frame-ancestors 'none'" in csp
    assert "default-src 'self'" in csp
