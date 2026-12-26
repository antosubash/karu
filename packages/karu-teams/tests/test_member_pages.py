"""The pages with the members of a team and its open invitations."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import timedelta
from typing import Any

import pytest
import sqlalchemy as sa
from karu import db
from member_app import filled_team, open_pages, outsider, send
from teams_app import Browser, User, about, add_user
from teams_models import ADMIN, MEMBER, delete_user, new_team

from karu_teams import (
    Role,
    Team,
    TeamsPackage,
    add_member,
    change_role,
    create_team,
    delete_team,
    invitations,
    invitations_of,
    invite,
    is_member,
    team_role,
)
from karu_teams.invitations import MAILS_PER_PERSON
from karu_teams.models import TeamInvitation, TeamMember

GUEST = "guest@example.com"


@pytest.fixture
async def client(database: str) -> AsyncGenerator[Browser]:
    async with open_pages(database) as browser:
        with browser.fake_mail():
            yield browser


async def role_in(team: Team, user: User) -> str | None:
    role = await team_role(team, user)
    return None if role is None else role.name


async def post(client: Browser, sender: User, path: str, **fields: Any) -> int:
    """Send a form that no page has, and return the status."""
    with client.acting_as(sender), client.without_csrf():
        return (await client.post(path, data=fields)).status_code


async def test_what_each_member_sees(client: Browser) -> None:
    team, users = await filled_team()
    await invite(team, GUEST, "member", by=users["olga"])
    path = f"/teams/{team.slug}/members"
    olga, ada = f"user={users['olga'].id}", f"user={users['ada'].id}"
    for name, can_manage in (("olga", True), ("ada", True), ("mia", False), ("vera", False)):
        with client.acting_as(users[name]):
            page = (await client.get(path)).assert_ok()
        page.assert_see_text_in_order(["olga@", "ada@", "mia@", "vera@"])
        for part in ("/invitations/new", GUEST, "/resend", "/cancel", ada):
            assert (part in page.text) is can_manage, (name, part)
        assert (olga in page.text) is (name == "olga")  # an admin can't change an owner


async def test_a_role_is_changed(client: Browser) -> None:
    team, users = await filled_team()
    base, mia = f"/teams/{team.slug}/members", users["mia"]
    edit = f"{base}/edit?user={mia.id}"
    with client.acting_as(users["ada"]):
        form = (await client.get(edit)).assert_ok()
        form.assert_see('<option value="member" selected>').assert_dont_see('value="owner"')
        saved = await send(client, edit, f"{base}/edit", **await about(mia), role="admin")
        saved.assert_ok().assert_see_text("The role of mia@example.com was saved.")
    assert await role_in(team, mia) == "admin"


async def test_a_member_is_removed(client: Browser) -> None:
    team, users = await filled_team()
    base, mia = f"/teams/{team.slug}/members", users["mia"]
    with client.acting_as(users["ada"]):
        gone = await send(
            client, f"{base}/edit?user={mia.id}", f"{base}/remove", **await about(mia)
        )
        gone.assert_ok().assert_see_text("mia@example.com is no longer in the team.")
        again = await send(client, base + "/edit?user=2", f"{base}/remove", **await about(mia))
        again.assert_ok().assert_see_text("This person isn't in the team any more.")
        away = await send(
            client, base + "/edit?user=2", f"{base}/remove", **await about(users["ada"])
        )  # herself
        away.assert_ok().assert_see_text("You left the team One.")
    assert not await is_member(team, mia)


async def test_nobody_gets_more_rights_with_a_post_of_their_own(client: Browser) -> None:
    team, users = await filled_team()
    base = f"/teams/{team.slug}"
    sent = await invite(team, "boss@example.com", "owner", by=users["olga"])
    ids = {name: user.id for name, user in users.items()}
    edit, remove = f"{base}/members/edit", f"{base}/members/remove"
    for name in ("mia", "vera"):  # they can't manage anyone
        user = users[name]
        assert await post(client, user, edit, **await about(users[name]), role="admin") == 403
        assert await post(client, user, edit, **await about(users["ada"]), role="viewer") == 403
        assert await post(client, user, remove, **await about(users["ada"])) == 403
        assert (
            await post(client, user, f"{base}/invitations/new", email=GUEST, role="viewer") == 403
        )
        for action in ("resend", "cancel"):
            assert await post(client, user, f"{base}/invitations/{sent.id}/{action}") == 403
        with client.acting_as(user):
            (await client.get(f"{edit}?user={ids['ada']}")).assert_forbidden()
            (await client.get(f"{edit}?user=nobody")).assert_forbidden()
            (await client.get(f"{base}/invitations/new")).assert_forbidden()
    ada = users["ada"]  # she can manage members, but isn't an owner
    assert await post(client, ada, edit, **await about(users["ada"]), role="owner") == 403
    assert await post(client, ada, edit, **await about(users["mia"]), role="owner") == 403
    assert await post(client, ada, edit, **await about(users["olga"]), role="viewer") == 403
    assert await post(client, ada, remove, **await about(users["olga"])) == 403
    assert await post(client, ada, f"{base}/invitations/new", email=GUEST, role="owner") == 403
    for action in ("resend", "cancel"):
        assert await post(client, ada, f"{base}/invitations/{sent.id}/{action}") == 403
    with client.acting_as(ada):
        (await client.get(f"{edit}?user={ids['olga']}")).assert_forbidden()
        page = await client.get(f"{base}/members")
        page.assert_see("boss@example.com").assert_dont_see(f"/invitations/{sent.id}/")
    assert [await role_in(team, users[n]) for n in ("olga", "ada", "mia", "vera")] == [
        "owner", "admin", "member", "viewer",
    ]  # fmt: skip
    assert [one.id for one in await invitations_of(team)] == [sent.id]


async def test_ids_of_another_team_do_nothing(client: Browser) -> None:
    team, users = await filled_team()
    otto = await outsider()
    other = await create_team(otto, "Two")
    await add_member(other, zoe := await add_user("zoe@example.com"), "member")
    sent = await invite(other, GUEST, "member", by=otto)
    base = f"/teams/{team.slug}"
    with client.acting_as(users["olga"]):
        for user_id in (zoe.id, "nobody", ""):
            (await client.get(f"{base}/members/edit", params={"user": user_id})).assert_not_found()
        (await client.get(f"{base}/members/edit", params={"user": "\x00"})).assert_status(400)
        for action in ("edit", "remove"):
            answer = await send(
                client, f"{base}/members/edit?user=1", f"{base}/members/{action}",
                **await about(zoe), role="viewer",
            )  # fmt: skip
            answer.assert_ok().assert_see_text("This person isn't in the team any more.")
        for action in ("resend", "cancel"):
            for sent_id in (sent.id, "nothing"):
                path = f"{base}/invitations/{sent_id}/{action}"
                answer = await send(client, f"{base}/invitations/new", path)
                answer.assert_ok().assert_see_text("answered or cancelled meanwhile")
            path = f"{base}/invitations/%00/{action}"
            (await send(client, f"{base}/invitations/new", path)).assert_status(400)
    assert await role_in(other, zoe) == "member"
    assert [one.id for one in await invitations_of(other)] == [sent.id]


async def test_the_last_owner_stays(client: Browser) -> None:
    team, users = await filled_team()
    base, olga = f"/teams/{team.slug}/members", users["olga"]
    edit = f"{base}/edit?user={olga.id}"
    with client.acting_as(olga):
        (await client.get(edit)).assert_ok().assert_dont_see("/members/remove")
        for action in ("edit", "remove"):
            answer = await send(
                client, edit, f"{base}/{action}", **await about(olga), role="viewer"
            )
            answer.assert_ok().assert_see_text("olga@example.com is the only owner of this team.")
        assert await role_in(team, olga) == "owner"
        await change_role(team, users["mia"], "owner")
        less = await send(client, edit, f"{base}/edit", **await about(olga), role="viewer")
        less.assert_ok().assert_dont_see("/invitations/new")
    assert await role_in(team, olga) == "viewer"


@pytest.mark.parametrize("role", ["", "boss", "\x00", "x" * 65])
async def test_an_unknown_role_is_told_in_the_form(client: Browser, role: str) -> None:
    team, users = await filled_team()
    base, mia = f"/teams/{team.slug}", users["mia"]
    edit = f"{base}/members/edit"
    with client.acting_as(users["olga"]):
        answer = await send(client, f"{edit}?user={mia.id}", edit, **await about(mia), role=role)
        answer.assert_ok().assert_see('aria-describedby="role-problem"')
        path = f"{base}/invitations/new"
        answer = await send(client, path, path, email=GUEST, role=role)
        answer.assert_ok().assert_see('aria-describedby="role-problem"').assert_see(GUEST)
    assert await role_in(team, mia) == "member"
    assert await invitations_of(team) == ()


async def test_an_invitation_is_sent_again_and_cancelled(client: Browser) -> None:
    team, users = await filled_team()
    base = f"/teams/{team.slug}"
    page = f"{base}/invitations/new"
    with client.acting_as(users["ada"]), client.fake_mail() as mail:
        (await client.get(page)).assert_ok().assert_dont_see('value="owner"')
        sent = await send(client, page, page, email=" Guest@Example.com ", role="member")
        sent.assert_ok().assert_see_text(f"We sent an invitation to {GUEST}.")
        (one,) = await invitations_of(team)
        assert (one.email, one.role and one.role.name) == (GUEST, "member")
        again = await send(client, page, f"{base}/invitations/{one.id}/resend")
        again.assert_ok().assert_see_text("We sent the invitation again.")
        await client.wait_background()
        assert len(mail.queued_messages()) == 2
        gone = await send(client, page, f"{base}/invitations/{one.id}/cancel")
        gone.assert_ok().assert_see_text("The invitation is cancelled.").assert_dont_see(GUEST)
    assert await invitations_of(team) == ()


@pytest.mark.parametrize(
    "email", ["", "nobody", "a@b@c", "x\r\nBcc: y@example.com", "a\x00@example.com", "é" * 300]
)
async def test_a_wrong_address_is_told_in_the_form(client: Browser, email: str) -> None:
    team, users = await filled_team()
    path = f"/teams/{team.slug}/invitations/new"
    with client.acting_as(users["olga"]):
        answer = await send(client, path, path, email=email, role="viewer")
        answer.assert_ok().assert_see('aria-describedby="email-problem"')
        answer.assert_see('<option value="viewer" selected>')
    assert await invitations_of(team) == ()


async def test_someone_in_the_team_is_not_invited(client: Browser) -> None:
    team, users = await filled_team()
    path = f"/teams/{team.slug}/invitations/new"
    with client.acting_as(users["olga"]):
        answer = await send(client, path, path, email="MIA@example.com", role="viewer")
        answer.assert_ok().assert_see_text("This person is in the team already.")
        one = await invite(team, GUEST, "member", by=users["olga"])
        await add_member(team, await add_user(GUEST), "viewer")
        answer = await send(client, path, f"/teams/{team.slug}/invitations/{one.id}/resend")
        answer.assert_ok().assert_see_text("This person is in the team already.")


async def test_too_many_invitations_are_told_in_the_form(client: Browser) -> None:
    team, users = await filled_team()
    path = f"/teams/{team.slug}/invitations/new"
    for n in range(MAILS_PER_PERSON):
        one = await invite(team, f"g{n}@example.com", "member", by=users["olga"])
    with client.acting_as(users["olga"]):
        answer = await send(client, path, path, email=GUEST, role="viewer")
        answer.assert_ok().assert_see_text("Too many invitations were sent. Try again in 60 min")
        answer.assert_see(GUEST)
        answer = await send(client, path, f"/teams/{team.slug}/invitations/{one.id}/resend")
        answer.assert_ok().assert_see_text("Too many invitations were sent.")


async def test_an_expired_invitation_can_be_cancelled_by_all_who_manage(client: Browser) -> None:
    team, users = await filled_team()
    one = await invite(team, GUEST, "owner", by=users["olga"])
    client.travel(timedelta(days=8))
    with client.acting_as(users["ada"]):
        page = await client.get(f"/teams/{team.slug}/members")
        page.assert_see_text("Expired on").assert_see(f"{one.id}/cancel")
        page.assert_dont_see(f"{one.id}/resend")


async def test_who_never_verified_invites_nobody(client: Browser) -> None:
    team, _users = await new_team()
    lea = await add_user("lea@example.com", is_verified=False)
    await add_member(team, lea, "admin")
    path = f"/teams/{team.slug}/invitations/new"
    with client.acting_as(lea):
        (await client.get(path)).assert_ok().assert_see('href="/verify-email"')
        with client.without_csrf():
            await client.post(path, data={"email": GUEST, "role": "viewer"})
    assert await invitations_of(team) == ()


async def test_deleted_accounts_are_left_out_and_long_lists_have_pages(client: Browser) -> None:
    team, users = await filled_team()
    await delete_user(users["vera"])
    for n in range(25):
        await add_member(team, await add_user(f"p{n}@example.com"), "member")
    path = f"/teams/{team.slug}/members"
    with client.acting_as(users["mia"]):
        first = (await client.get(path)).assert_ok()
        first.assert_see("page=2").assert_dont_see("vera@").assert_dont_see("p24@")
        (await client.get(f"{path}?page=2")).assert_see("p24@").assert_see("page=1")


async def test_a_role_that_the_app_dropped_gives_no_rights(database: str) -> None:
    fewer = TeamsPackage(team_roles=(ADMIN, MEMBER))
    async with open_pages(database, fewer) as client:
        team, users = await new_team(ada="admin", vera="member")
        one = await invite(team, GUEST, "member", by=users["olga"])
        async with db.session() as session:
            theirs = TeamMember.user_id == str(users["vera"].id)
            await session.execute(sa.update(TeamMember).where(theirs).values(role="viewer"))
            await session.execute(sa.update(TeamInvitation).values(role="viewer"))
        path = f"/teams/{team.slug}/members"
        with client.acting_as(users["vera"]):
            (await client.get(path)).assert_ok().assert_dont_see("/invitations/new")
            (await client.get("/teams")).assert_ok().assert_see_text("No role")
        with client.acting_as(users["olga"]):
            page = (await client.get(path)).assert_ok()
            page.assert_see_text("viewer (the app has no such role)")
            page.assert_see(f"{one.id}/cancel").assert_dont_see(f"{one.id}/resend")
            answer = await send(
                client, f"{path}/edit?user=1", f"/teams/{team.slug}/invitations/{one.id}/resend"
            )
            answer.assert_ok().assert_see_text("The role of this invitation doesn't exist")


@pytest.mark.parametrize("action", ["edit", "remove"])
async def test_a_form_about_an_account_that_is_gone_changes_nobody(
    database: str, action: str
) -> None:
    """SQLite can give its id to the next account, between the page and the click."""
    async with open_pages(database) as client:
        team, users = await filled_team()
        client.acting_as(users["olga"])
        base, mia = f"/teams/{team.slug}/members", users["mia"]
        page = f"{base}/edit?user={mia.id}"
        fields = {**await about(mia, role="viewer"), "since": "earlier"}
        answer = await send(client, page, f"{base}/{action}", **fields)
        answer.assert_dont_see("was saved").assert_dont_see("no longer in the team")
        role = await team_role(team, mia)
        assert role is not None
        assert role.name == "member"


async def test_a_team_that_is_deleted_during_an_invitation_is_not_found(
    client: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    team, users = await filled_team()
    count_mail = invitations._count_mail

    async def count_and_delete(*args: Any) -> None:
        await count_mail(*args)
        await delete_team(team)

    monkeypatch.setattr(invitations, "_count_mail", count_and_delete)
    path = f"/teams/{team.slug}/invitations/new"
    assert await post(client, users["olga"], path, email=GUEST, role="member") == 404


async def test_the_invite_form_says_what_each_role_may_do(client: Browser) -> None:
    team, users = await filled_team()
    with client.acting_as(users["olga"]):
        page = (await client.get(f"/teams/{team.slug}/invitations/new")).assert_ok()
    page.assert_see_text_in_order(
        [
            "Owner: Everything, also rename and delete the team.",
            "admin: Can invite people, and change or remove members who may do no more than "
            "this role.",
            "member: Can't invite, change or remove members.",
        ]
    )


async def test_who_can_not_invite_is_told_whom_to_ask(client: Browser) -> None:
    team, users = await filled_team()
    path = f"/teams/{team.slug}/members"
    for name, told in (("mia", True), ("olga", False)):
        with client.acting_as(users[name]):
            page = (await client.get(path)).assert_ok()
        assert ("ask an owner or another person" in page.text) is told, name


async def test_the_only_owner_gets_no_form_that_would_be_refused(client: Browser) -> None:
    team, users = await filled_team()
    olga = users["olga"]
    edit = f"/teams/{team.slug}/members/edit?user={olga.id}"
    with client.acting_as(olga):
        page = (await client.get(edit)).assert_ok()
        page.assert_see_text("You are the only owner of this team.").assert_dont_see("<select")
        await change_role(team, users["mia"], "owner")
        (await client.get(edit)).assert_ok().assert_see("<select")


async def test_a_description_of_a_role_is_shown_with_what_the_package_knows(database: str) -> None:
    viewer = Role("viewer", description="Reads the projects.")
    async with open_pages(database, TeamsPackage(team_roles=(ADMIN, MEMBER, viewer))) as client:
        team, users = await filled_team()
        with client.acting_as(users["olga"]):
            page = (await client.get(f"/teams/{team.slug}/invitations/new")).assert_ok()
        page.assert_see_text("viewer: Can't invite, change or remove members. Reads the projects.")
