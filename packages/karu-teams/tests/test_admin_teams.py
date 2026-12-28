"""The pages about teams in the admin panel."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from typing import Any

import pytest
import sqlalchemy as sa
from karu import db
from panel_app import history, open_panel, panel_options
from teams_app import Browser, User, about, add_user
from teams_models import add_project, delete_user

from karu_teams import (
    Team,
    accounts,
    add_member,
    create_team,
    grant_role,
    invitations_of,
    invite,
    is_member,
    members_of,
    team_role,
)
from karu_teams.admin import members, roles
from karu_teams.admin import teams as handlers
from karu_teams.admin.shared import find_account
from karu_teams.models import TeamMember


@pytest.fixture
async def client(database: str) -> AsyncGenerator[Browser]:
    async with open_panel(database) as (browser, _boss):
        yield browser


async def _team(name: str = "Acme") -> tuple[Team, User]:
    olga = await add_user(f"olga@{name.lower()}.example")
    return await create_team(olga, name), olga


async def _stored(team: Team) -> Team | None:
    async with db.session() as session:
        return await session.get(Team, team.id)


async def test_the_list_finds_teams_by_name_and_slug(client: Browser) -> None:
    (await client.get("/admin/teams")).assert_ok().assert_see_text("There are no teams here")
    acme, _ = await _team()
    other, _ = await _team("Bolt_100%")
    await add_member(acme, await add_user("mia@example.com"), "member")
    shown = (await client.get("/admin/teams")).assert_ok()
    shown.assert_see_text_in_order(["Acme", acme.slug, "2"])
    shown.assert_see_text_in_order(["Bolt_100%", other.slug, "1"])
    shown.assert_see('<a href="/admin/teams" aria-current="page">Teams</a>')
    for term, found in (("acm", True), (acme.slug[-8:], True), ("_", False), ("%25", False)):
        page = (await client.get(f"/admin/teams?q={term}")).assert_ok()
        assert (acme.slug in page.text) is found, term
    nothing = await client.get("/admin/teams?q=zzz")
    nothing.assert_ok().assert_see_text("No team has this in its name or slug")
    (await client.get("/admin/teams?q=%00zzz")).assert_status(400).assert_dont_see(acme.slug)


async def test_the_list_has_pages_and_keeps_the_search(client: Browser) -> None:
    async with db.session() as session:
        for number in range(26):
            team = Team(name=f"Team {number:02}", slug=f"team-{number:02}")
            team.id = f"{number:026}"  # those made in the same moment have no order
            session.add(team)
    first = (await client.get("/admin/teams?q=team")).assert_ok()
    first.assert_see_text("team-25").assert_dont_see("team-00")
    first.assert_see('rel="next" href="/admin/teams?page=2&amp;q=team"')
    second = (await client.get("/admin/teams?page=2&q=team")).assert_ok()
    second.assert_see_text("team-00").assert_dont_see("team-25").assert_dont_see('rel="next"')
    (await client.get("/admin/teams?page=999999999")).assert_ok()
    (await client.get("/admin/teams?page=two")).assert_status(400)


async def test_a_large_team_is_not_counted_to_the_end(
    client: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(handlers, "_MOST", 1)
    team, _ = await _team()
    await _team("Bolt")
    await add_member(team, await add_user("mia@example.com"), "member")
    await add_member(team, await add_user("ben@example.com"), "member")
    assert (await client.get("/admin/teams")).text.count("more than 1") == 1
    (await client.get(f"/admin/teams/{team.slug}")).assert_see_text("more than 1")


async def test_the_page_of_a_team_lists_its_members(client: Browser) -> None:
    team, olga = await _team()
    await _team("Bolt")
    await add_member(team, mia := await add_user("mia@example.com"), "member")
    async with db.session() as session:
        await session.execute(
            sa.update(TeamMember).where(TeamMember.user_id == str(mia.id)).values(role="old")
        )
    shown = (await client.get(f"/admin/teams/{team.slug}")).assert_ok()
    shown.assert_see_text_in_order([olga.email, "Owner", mia.email, "old (the app has no such"])
    shown.assert_dont_see("olga@bolt.example")
    edit = await client.get(f"/admin/teams/{team.slug}/members/edit?user={mia.id}")
    edit.assert_ok().assert_see('<option value="">old (the app has no such role)</option>')


async def test_the_members_have_pages(client: Browser) -> None:
    team, _ = await _team()
    async with db.session() as session:
        for number in range(25):
            session.add(
                TeamMember(
                    team_id=team.id,
                    user_id=f"gone-{number}",
                    account_created_at=None,
                    role="member",
                )
            )
    first = (await client.get(f"/admin/teams/{team.slug}")).assert_ok()
    first.assert_see_text("gone-23").assert_dont_see("gone-24")
    second = await client.get(f"/admin/teams/{team.slug}?page=2")
    second.assert_ok().assert_see_text("gone-24").assert_dont_see("gone-23")


async def test_a_team_is_renamed(client: Browser) -> None:
    team, _ = await _team()
    path = f"/admin/teams/{team.slug}/edit"
    (await client.get(path)).assert_ok().assert_see('value="Acme"')
    (await client.post(path, data={"name": " New  name "})).assert_redirect(
        f"/admin/teams/{team.slug}"
    )
    (await client.get(f"/admin/teams/{team.slug}")).assert_see_text("The team was saved")
    (await client.post(path, data={"name": "New name"})).assert_status(303)
    stored = await _stored(team)
    assert stored is not None
    assert (stored.name, stored.slug) == ("New name", team.slug)
    assert await history() == [("Changed a team", "New name", "Name")]


@pytest.mark.parametrize("name", ["", "   ", "x" * 101, "\x00", "\x1f"])
async def test_a_wrong_name_is_told_in_the_form(client: Browser, name: str) -> None:
    team, _ = await _team()
    path = f"/admin/teams/{team.slug}/edit"
    (await client.get(path)).assert_ok()
    (await client.post(path, data={"name": name})).assert_redirect(path)
    (await client.get(path)).assert_see('aria-describedby="name-problem" aria-invalid="true"')
    stored = await _stored(team)
    assert stored is not None
    assert stored.name == "Acme"
    assert await history() == []


async def test_a_user_is_added(client: Browser) -> None:
    team, olga = await _team()
    mia = await add_user("mia@example.com")
    path = f"/admin/teams/{team.slug}/members/new"
    (await client.get(path)).assert_ok().assert_see('<option value="owner">Owner</option>')
    sent = {"email": " Mia@example.com ", "role": "viewer"}
    (await client.post(path, data=sent)).assert_redirect(f"/admin/teams/{team.slug}")
    shown = await client.get(f"/admin/teams/{team.slug}")
    shown.assert_see_text("mia@example.com is in the team now")
    role = await team_role(team, mia)
    assert role is not None
    assert role.name == "viewer"
    await client.post(path, data={"email": olga.email, "role": "viewer"})
    shown = await client.get(f"/admin/teams/{team.slug}")
    shown.assert_see_text("was in the team already. Nothing changed.")
    assert await history() == [("Added a member", "Acme: mia@example.com", None)]


@pytest.mark.parametrize(
    ("email", "role", "problem"),
    [
        ("nobody@example.com", "member", "No user has this email address"),
        ("a\x00b", "member", "must not contain a NUL character"),
        ("", "member", "email-problem"),
        ("x" * 256, "member", "email-problem"),
        ("mia@example.com", "staff", "Choose a role from the list"),  # one in the whole app
        ("mia@example.com", "", "role-problem"),
        ("mia@example.com", "x" * 65, "role-problem"),
    ],
)
async def test_wrong_input_is_told_in_the_form(
    client: Browser, email: str, role: str, problem: str
) -> None:
    team, _ = await _team()
    await add_user("mia@example.com")
    path = f"/admin/teams/{team.slug}/members/new"
    (await client.get(path)).assert_ok()
    (await client.post(path, data={"email": email, "role": role})).assert_redirect(path)
    (await client.get(path)).assert_see(problem)
    assert len(await members_of(team)) == 1
    assert await history() == []


async def test_an_address_that_nobody_proved_must_be_confirmed(client: Browser) -> None:
    team, _ = await _team()
    mia = await add_user("mia@example.com", is_verified=False)
    await add_user("eve@example.com", is_verified=False)
    path = f"/admin/teams/{team.slug}/members/new"
    await client.get(path)
    sent = {"email": mia.email, "role": "member"}
    (await client.post(path, data=sent)).assert_redirect(path)
    asked = (await client.get(path)).assert_see_text("never proved that the address is theirs")
    asked.assert_see('name="confirmed" value="mia@example.com"')
    asked.assert_see('<option value="member" selected>')
    # A tick counts only for the address that it was asked for.
    other = {"email": "eve@example.com", "role": "member", "confirmed": mia.email}
    (await client.post(path, data=other)).assert_redirect(path)
    assert len(await members_of(team)) == 1
    done = await client.post(path, data={**sent, "confirmed": mia.email})
    done.assert_redirect(f"/admin/teams/{team.slug}")
    assert await is_member(team, mia)


async def test_an_account_without_its_time_is_refused(client: Browser) -> None:
    team, _ = await _team()
    mia = await add_user("mia@example.com")
    async with db.session() as session:
        await session.execute(sa.update(User).where(User.id == mia.id).values(created_at=None))
    path = f"/admin/teams/{team.slug}/members/new"
    await client.get(path)
    await client.post(path, data={"email": mia.email, "role": "member"})
    (await client.get(path)).assert_see_text("has nothing in created_at")


async def test_a_role_is_changed_and_a_member_removed(client: Browser) -> None:
    team, olga = await _team()
    await add_member(team, mia := await add_user("mia@example.com"), "member")
    base, sent = f"/admin/teams/{team.slug}", await about(mia, role="admin")
    edit = (await client.get(f"{base}/members/edit?user={mia.id}")).assert_ok()
    edit.assert_see('<option value="member" selected>')
    for _ in range(2):  # the second time changes nothing
        (await client.post(f"{base}/members/edit", data=sent)).assert_redirect(base)
    role = await team_role(team, mia)
    assert role is not None
    assert role.name == "admin"
    (await client.post(f"{base}/members/remove", data=sent)).assert_redirect(base)
    (await client.get(base)).assert_see_text("mia@example.com is no longer in the team")
    assert not await is_member(team, mia)
    assert await history() == [
        ("Changed a member", "Acme: mia@example.com", "Role"),
        ("Removed a member", "Acme: mia@example.com", None),
    ]
    assert await is_member(team, olga)


async def test_a_wrong_role_for_a_member_is_told(client: Browser) -> None:
    team, olga = await _team()
    path = f"/admin/teams/{team.slug}/members/edit"
    await add_member(team, await add_user("mia@example.com"), "owner")  # so the form shows
    await client.get(f"{path}?user={olga.id}")
    (await client.post(path, data=await about(olga, role="staff"))).assert_redirect(
        f"{path}?user={olga.id}"
    )
    (await client.get(f"{path}?user={olga.id}")).assert_see_text("Choose a role from the list")


@pytest.mark.parametrize("action", ["edit", "remove"])
async def test_the_only_owner_stays(client: Browser, action: str) -> None:
    team, olga = await _team()
    path, sent = f"/admin/teams/{team.slug}/members", await about(olga, role="admin")
    done = await client.post(f"{path}/{action}", data=sent)
    done.assert_redirect(f"{path}/edit?user={olga.id}")
    shown = await client.get(f"{path}/edit?user={olga.id}")
    shown.assert_see_text("is the only owner of this team")
    role = await team_role(team, olga)
    assert role is not None
    assert role.name == "owner"
    assert await history() == []


async def test_a_member_whose_account_is_gone_can_be_removed(client: Browser) -> None:
    team, olga = await _team()
    await add_member(team, mia := await add_user("mia@example.com"), "owner")
    await delete_user(mia)
    base, sent = f"/admin/teams/{team.slug}", await about(mia, role="member")
    (await client.get(base)).assert_see_text(f"Deleted account #{mia.id}")
    edit = (await client.get(f"{base}/members/edit?user={mia.id}")).assert_ok()
    edit.assert_see_text("This account is gone").assert_dont_see("<select")
    (await client.post(f"{base}/members/edit", data=sent)).assert_not_found()
    (await client.post(f"{base}/members/remove", data=sent)).assert_redirect(base)
    (await client.get(base)).assert_ok().assert_see_text(olga.email)
    assert await history() == [("Removed a member", f"Acme: #{mia.id}", None)]
    (await client.post(f"{base}/members/remove", data=sent)).assert_not_found()


async def test_the_invitations_of_a_member_who_is_gone_go_too(client: Browser) -> None:
    team, olga = await _team()
    await add_member(team, mia := await add_user("mia@example.com"), "owner")
    with client.fake_mail():
        await invite(team, "sam@example.com", "member", by=mia)
        await invite(team, "tom@example.com", "member", by=olga)
        await client.wait_background()
    await delete_user(mia)
    path = f"/admin/teams/{team.slug}/members/remove"
    (await client.post(path, data=await about(mia))).assert_redirect()
    assert [invitation.email for invitation in await invitations_of(team)] == ["tom@example.com"]


async def test_an_invitation_to_someone_who_is_removed_goes_too(client: Browser) -> None:
    """Also if their account has no time, so that the membership didn't count."""
    team, olga = await _team()
    mia = await add_user("mia@example.com")
    with client.fake_mail():
        await invite(team, mia.email, "admin", by=olga)
        await client.wait_background()
    await add_member(team, mia, "member")
    sent = await about(mia)
    async with db.session() as session:
        await session.execute(sa.update(User).where(User.id == mia.id).values(created_at=None))
    (await client.post(f"/admin/teams/{team.slug}/members/remove", data=sent)).assert_redirect()
    assert await invitations_of(team) == ()


@pytest.mark.parametrize("action", ["edit", "remove"])
async def test_the_form_of_a_member_without_a_time_works(
    client: Browser, action: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As in an app whose users have no ``created_at``."""
    monkeypatch.setattr(accounts, "_account", lambda user: accounts.Account(str(user.id), None))
    await db.table("teams_roles").update({"account_created_at": None})
    team, _ = await _team()
    await add_member(team, mia := await add_user("mia@example.com"), "member")
    base = f"/admin/teams/{team.slug}"
    (await client.get(f"{base}/members/edit?user={mia.id}")).assert_see('name="since" value=""')
    sent = await about(mia, role="admin")
    (await client.post(f"{base}/members/{action}", data=sent)).assert_redirect(base)
    assert len(await history()) == 1


@pytest.mark.parametrize("action", ["edit", "remove"])
async def test_a_double_click_is_one_change(client: Browser, action: str) -> None:
    team, _ = await _team()
    await add_member(team, mia := await add_user("mia@example.com"), "member")
    sent, path = await about(mia, role="admin"), f"/admin/teams/{team.slug}/members/{action}"
    await asyncio.gather(*(client.post(path, data=sent) for _ in range(3)))
    assert len(await history()) == 1


@pytest.mark.parametrize("page", ["teams/{slug}/members/new", "teams-roles/new"])
async def test_an_account_that_is_deleted_meanwhile_gets_nothing(
    client: Browser, page: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    team, _ = await _team()
    mia, path = await add_user("mia@example.com"), "/admin/" + page.format(slug=team.slug)

    async def find_and_delete(form: Any) -> Any:
        user = await find_account(form)
        await delete_user(user)
        return user

    for module in (members, roles):
        monkeypatch.setattr(module, "find_account", find_and_delete)
    role = "staff" if "roles" in page else "member"
    await client.get(path)
    (await client.post(path, data={"email": mia.email, "role": role})).assert_redirect(path)
    (await client.get(path)).assert_see_text("No user has this email address")
    assert await history() == []


async def test_a_member_who_took_over_an_id_stays(client: Browser) -> None:
    team, _ = await _team()
    await add_member(team, mia := await add_user("mia@example.com"), "member")
    sent = await about(mia, role="admin")
    for action in ("edit", "remove"):
        path = f"/admin/teams/{team.slug}/members/{action}"
        (await client.post(path, data={**sent, "since": "earlier"})).assert_not_found()
    assert await is_member(team, mia)
    assert await history() == []


async def test_an_account_without_a_time_is_not_called_deleted(client: Browser) -> None:
    team, _ = await _team()
    await add_member(team, mia := await add_user("mia@example.com"), "member")
    async with db.session() as session:
        await session.execute(sa.update(User).where(User.id == mia.id).values(created_at=None))
    page = await client.get(f"/admin/teams/{team.slug}/members/edit?user={mia.id}")
    page.assert_see_text(f"Account #{mia.id}").assert_see_text("has nothing in created_at")
    page.assert_dont_see("is gone")


async def test_what_is_not_there_or_in_another_team_is_not_found(client: Browser) -> None:
    team, olga = await _team()
    _, stranger = await _team("Bolt")
    base = f"/admin/teams/{team.slug}/members"
    for user_id in (str(stranger.id), "999", "", "%27"):
        (await client.get(f"{base}/edit?user={user_id}")).assert_not_found()
    (await client.get(f"{base}/edit?user=a%00b")).assert_status(400)
    sent = await about(stranger, role="member")
    for action in ("edit", "remove"):
        (await client.post(f"{base}/{action}", data=sent)).assert_not_found()
    for path in ("", "/edit", "/delete", "/members/new", f"/members/edit?user={olga.id}"):
        for slug in ("nothing", team.id):
            (await client.get(f"/admin/teams/{slug}{path}")).assert_not_found()
        (await client.get(f"/admin/teams/a%00b{path}")).assert_status(400)
    (await client.post("/admin/teams/nothing/delete")).assert_not_found()
    assert await history() == []


async def test_a_team_is_deleted_after_a_question(client: Browser) -> None:
    team, olga = await _team()
    path = f"/admin/teams/{team.slug}/delete"
    (await client.get(path)).assert_ok().assert_see_text("Delete Acme?")
    assert await _stored(team) is not None
    (await client.post(path)).assert_redirect("/admin/teams")
    (await client.get("/admin/teams")).assert_see_text("The team Acme is deleted")
    assert await _stored(team) is None
    assert await history() == [("Deleted a team", "Acme", None)]
    async with db.session() as session:
        assert await session.get(User, olga.id) is not None


async def test_a_team_with_records_is_not_deleted(client: Browser) -> None:
    team, olga = await _team()
    await add_project(team, "Plan")
    base = f"/admin/teams/{team.slug}"
    (await client.post(f"{base}/delete")).assert_redirect(base)
    (await client.get(base)).assert_see_text("The team still has records in the app")
    assert await is_member(team, olga)
    assert await history() == []


async def test_only_operators_see_the_pages(client: Browser) -> None:
    team, olga = await _team()
    base = f"/admin/teams/{team.slug}"
    pages = ["/admin/teams", base, f"{base}/edit", f"{base}/delete", f"{base}/members/new"]
    pages.append(f"{base}/members/edit?user={olga.id}")
    changes = [f"{base}/edit", f"{base}/delete", f"{base}/members/new", f"{base}/members/edit"]
    changes.append(f"{base}/members/remove")
    client.acting_as(olga)  # owns the team, and may enter the panel
    (await client.get("/admin")).assert_ok().assert_dont_see("/admin/teams")
    sent = await about(olga, name="Mine", role="member", email=olga.email)
    for path in pages:
        (await client.get(path)).assert_forbidden()
    for path in changes:
        (await client.post(path, data=sent)).assert_forbidden()
    assert await history() == []


async def test_a_guest_is_sent_to_the_sign_in(database: str) -> None:
    options = panel_options(DB_URL=database)
    async with Browser(options) as client, client.refresh_database():
        for path in ("/admin/teams", "/admin/teams/acme", "/admin/teams-roles/new"):
            (await client.get(path)).assert_redirect("/admin/login")
        (await client.post("/admin/teams/acme/delete")).assert_status(419)


async def test_a_form_without_its_token_is_refused(database: str) -> None:
    options = panel_options(DB_URL=database)
    async with Browser(options) as client, client.refresh_database():
        boss = await add_user("boss@example.com")
        await grant_role(boss, "staff")
        client.acting_as(boss)
        team, _ = await _team()
        (await client.get(f"/admin/teams/{team.slug}")).assert_ok()
        (await client.post(f"/admin/teams/{team.slug}/delete")).assert_status(419)
        assert await _stored(team) is not None


async def test_the_only_owner_gets_no_form_that_would_be_refused(client: Browser) -> None:
    team, olga = await _team()
    path = f"/admin/teams/{team.slug}/members/edit?user={olga.id}"
    page = (await client.get(path)).assert_ok()
    page.assert_see_text("is the only owner of this team").assert_dont_see("<select")
    page.assert_dont_see("/members/remove")
    await add_member(team, await add_user("mia@example.com"), "owner")
    (await client.get(path)).assert_ok().assert_see("<select").assert_see("/members/remove")


async def test_the_role_of_a_member_is_explained(client: Browser) -> None:
    team, _olga = await _team()
    page = (await client.get(f"/admin/teams/{team.slug}/members/new")).assert_ok()
    page.assert_see_text("Everything, also rename and delete the team.")


async def test_team_detail_labels_id_in_uppercase(client: Browser) -> None:
    team, _olga = await _team()
    page = (await client.get(f"/admin/teams/{team.slug}")).assert_ok()
    page.assert_see("<dt>ID</dt>").assert_dont_see("<dt>Id</dt>")
