"""The page behind the link of an invitation, and the way to it through a login or a sign-up."""

from __future__ import annotations

import re
import shutil
from collections.abc import AsyncGenerator
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import sqlalchemy as sa
from karu import StartupError, db
from karu.testing import MailFake
from karu.testing.web import TestResponse
from member_app import PAGES, filled_team, open_pages, send, token_in
from teams_app import Browser, User, add_user
from teams_models import TEAM_ROLES, forget_created_at, new_team, team_options

from karu_teams import (
    TeamsPackage,
    add_member,
    find_invitation,
    invitations_of,
    invite,
    is_member,
    team_role,
)

GUEST = "guest@example.com"


@pytest.fixture
async def client(database: str) -> AsyncGenerator[Browser]:
    async with open_pages(database) as browser:
        yield browser


async def link_to(client: Browser, mail: MailFake, address: str = GUEST) -> str:
    """The newest link that someone got by mail, as a path of the app."""
    await client.wait_background()
    texts = [m.text or "" for m in mail.queued_messages() if m.all_recipients() == (address,)]
    url = urlsplit(re.findall(r"http\S+", texts[-1])[-1])
    return f"{url.path}?{url.query}"


async def answer(client: Browser, link: str, action: str = "/join") -> TestResponse:
    return await send(client, link, action, token=link.partition("token=")[2])


async def go_on_as_a_guest(client: Browser, link: str, to: str) -> TestResponse:
    """Choose "Log in" or "Sign up" on the page that a guest gets, and return the page after it."""
    token = link.partition("token=")[2]
    sent = await send(client, link, "/join/continue", token=token, to=to)
    return sent.assert_ok().assert_see_text(f"To join the team One, continue with {GUEST}.")


async def test_the_way_from_the_mail_through_the_login(client: Browser) -> None:
    team, users = await new_team()
    password = await client.app.hasher.make("a long password")
    guest = await add_user(GUEST)
    await client.app.users.update_password(guest, password)
    with client.fake_mail() as mail:
        await invite(team, GUEST, "member", by=users["olga"])
        link = await link_to(client, mail)
        invited = (await client.get(link)).assert_ok()
        invited.assert_see_text_in_order(["Join One", GUEST]).assert_see('value="register"')
        login = await go_on_as_a_guest(client, link, "login")
        login.assert_see("<h1>Log in</h1>").assert_see(f'value="{GUEST}"')
        fields = {"_token": token_in(login), "email": GUEST}
        sent = await client.post("/login", data={**fields, "password": "a long password"})
        assert sent.headers["location"].endswith(link)
        page = (await client.get(link)).assert_ok()
        page.assert_see_text_in_order(["Join One", "Your role there will be: member.", GUEST])
        assert not await is_member(team, guest)  # opening the link answers nothing
        joined = await answer(client, link)
    joined.assert_ok().assert_see_text("You are in the team One now.")
    role = await team_role(team, guest)
    assert role is not None and role.name == "member"
    assert await invitations_of(team) == ()


async def test_the_way_from_the_mail_through_a_sign_up(client: Browser) -> None:
    team, users = await new_team()
    with client.fake_mail() as mail:
        await invite(team, GUEST, "member", by=users["olga"])
        link = await link_to(client, mail)
        signup = await go_on_as_a_guest(client, link, "register")
        fields = {"_token": token_in(signup), "email": GUEST}
        made = await client.post("/register", data={**fields, "password": "a long password"})
        made.assert_redirect("/verify-email")
        (await client.get(link)).assert_redirect("/verify-email")
        notice = await client.get("/verify-email")
        notice.assert_see_text("Verify your email address to join the team One.")
        verified = await client.get(await link_to(client, mail))
        assert verified.headers["location"].endswith(link)
        (await answer(client, link)).assert_ok().assert_see_text("You are in the team One now.")


async def test_who_just_verified_an_address_can_join(tmp_path: Path) -> None:
    """A replica of the database may still have the account as it was before."""
    main, replica = tmp_path / "app.db", tmp_path / "old.db"
    urls = {
        "DB_URL": f"sqlite+aiosqlite:///{main}",
        "DB_READ_URLS": f"sqlite+aiosqlite:///{replica}",
    }
    async with Browser(team_options(PAGES, DB_URL=urls["DB_URL"])) as client:
        (await client.command().run("migrate")).assert_success()
        async with client.app.scope():
            guest = await add_user(GUEST, is_verified=False)
    shutil.copy(main, replica)
    async with Browser(team_options(PAGES, **urls)) as client:
        with client.fake_mail() as mail:
            async with client.app.scope():
                team, users = await new_team()
                await invite(team, GUEST, "member", by=users["olga"])
            link = await link_to(client, mail)
        with client.acting_as(guest):
            (await client.get(link)).assert_ok().assert_dont_see_text("Your role there")
            async with client.app.scope(), db.session() as session:
                await session.execute(sa.update(User).values(is_verified=True))
            (await client.get(link)).assert_ok().assert_see_text("Your role there")


async def test_an_unverified_account_does_not_join(client: Browser) -> None:
    team, users = await new_team()
    guest = await add_user(GUEST, is_verified=False)
    with client.fake_mail() as mail:
        await invite(team, GUEST, "member", by=users["olga"])
        link = await link_to(client, mail)
    with client.acting_as(guest), client.without_csrf():
        sent = await client.post("/join", data={"token": link.partition("token=")[2]})
        assert sent.assert_status(303).headers["location"] == link
    assert not await is_member(team, guest)
    assert len(await invitations_of(team)) == 1


async def test_an_app_without_a_page_to_verify_says_what_to_do(database: str) -> None:
    async with open_pages(database, has_login=False) as client, client.fake_mail() as mail:
        team, users = await new_team()
        guest = await add_user(GUEST, is_verified=False)
        await invite(team, GUEST, "member", by=users["olga"])
        link = await link_to(client, mail)
        with client.acting_as(guest):
            (await client.get(link)).assert_ok().assert_see_text("Verify your email address first.")
        invited = (await client.get(link)).assert_ok()
        invited.assert_see('value="login"').assert_dont_see('value="register"')


async def test_another_account_is_told_whom_it_is_for(client: Browser) -> None:
    team, users = await filled_team()
    password = await client.app.hasher.make("a long password")
    mia = users["mia"]
    await client.app.users.update_password(mia, password)
    with client.fake_mail() as mail:
        await invite(team, GUEST, "member", by=users["olga"])
        link = await link_to(client, mail)
    fields = {"_token": token_in(await client.get("/login")), "email": "mia@example.com"}
    await client.post("/login", data={**fields, "password": "a long password"})
    page = (await client.get(link)).assert_ok()
    page.assert_see_text(f"is for {GUEST}.").assert_see_text("logged in as mia@example.com.")
    page.assert_dont_see('action="/join"')
    for action in ("/join", "/join/decline"):  # the form of a page that it doesn't get
        (await answer(client, link, action)).assert_ok().assert_see_text(f"is for {GUEST}.")
    assert len(await invitations_of(team)) == 1
    sent = {"_token": token_in(page), "token": link.partition("token=")[2]}
    out = (await client.post("/join/sign-out", data=sent)).assert_status(303)
    assert out.headers["location"] == link
    (await client.get(link)).assert_ok().assert_see('value="login"')


async def test_an_invitation_is_declined(client: Browser) -> None:
    team, users = await new_team()
    guest = await add_user(GUEST)
    with client.fake_mail() as mail:
        await invite(team, GUEST, "member", by=users["olga"])
        link = await link_to(client, mail)
    with client.acting_as(guest):
        no = await answer(client, link, "/join/decline")
        no.assert_ok().assert_see_text("You declined the invitation.")
        (await client.get(link)).assert_not_found().assert_see_text("This invitation doesn't work")
    assert not await is_member(team, guest)
    assert await invitations_of(team) == ()


async def test_who_is_in_the_team_already_opens_it(client: Browser) -> None:
    team, users = await new_team()
    guest = await add_user(GUEST)
    with client.fake_mail() as mail:
        await invite(team, GUEST, "member", by=users["olga"])
        link = await link_to(client, mail)
    await add_member(team, guest, "admin")
    with client.acting_as(guest):
        (await client.get(link)).assert_ok().assert_see_text("You are in this team already.")
        (await answer(client, link)).assert_ok()
    role = await team_role(team, guest)
    assert role is not None and role.name == "admin"


@pytest.mark.parametrize("query", ["", "?token=", "?token=wrong", "?token=%ff", "?other=1"])
async def test_a_link_that_is_no_good(client: Browser, query: str) -> None:
    user = await add_user()
    with client.acting_as(user), client.without_csrf():
        gone = (await client.get(f"/join{query}")).assert_not_found()
        gone.assert_see_text("This invitation doesn't work").assert_see('href="/teams"')
        for path in ("/join", "/join/decline"):
            sent = await client.post(path, data={"token": "wrong"})
            sent.assert_status(303)
            (await client.get(sent.headers["location"])).assert_not_found()
            (await client.post(path)).assert_status(303)


async def test_a_link_with_a_nul_is_a_bad_request(client: Browser) -> None:
    with client.acting_as(await add_user()):
        (await client.get("/join?token=%00%ff")).assert_status(400)


async def test_an_expired_link(client: Browser) -> None:
    team, users = await new_team()
    guest = await add_user(GUEST)
    with client.fake_mail() as mail:
        await invite(team, GUEST, "member", by=users["olga"])
        link = await link_to(client, mail)
    client.travel(timedelta(days=8))
    with client.acting_as(guest):
        (await client.get(link)).assert_not_found().assert_see_text("expired")


async def test_the_token_stays_in_the_app(
    database: str, capfd: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    async with open_pages(database, LOG_CHANNEL="stderr", LOG_LEVEL="debug") as client:
        token = await _use_link(client)
        logged = "".join(capfd.readouterr()) + caplog.text
        assert "/join" in logged
        assert token not in logged


async def _use_link(client: Browser) -> str:
    """Open a link as everyone who can, and return its token."""
    team, users = await new_team()
    guest = await add_user(GUEST)
    with client.fake_mail() as mail:
        await invite(team, GUEST, "member", by=users["olga"])
        link = await link_to(client, mail)
    token = link.partition("token=")[2]
    answers = [await client.get(link)]
    with client.acting_as(users["olga"]):
        answers.append(await client.get(link))
    with client.acting_as(guest):
        answers += [await client.get(link), await client.get("/join?token=wrong")]
        with client.without_csrf():
            answers.append(await client.post("/join", data={"token": token}))
    for one in answers:
        one.assert_header("referrer-policy", "no-referrer")
        one.assert_header("cache-control", "no-store")
        one.assert_header("x-frame-options", "DENY")
    assert await find_invitation(token) is None
    return token


async def test_an_app_with_its_own_page_gets_no_other_one(database: str) -> None:
    package = TeamsPackage(team_roles=TEAM_ROLES, invitation_url="/welcome?t={token}")
    async with open_pages(database, package) as client:
        (await client.get("/join")).assert_not_found()
        (await client.get("/teams")).assert_redirect("/login")


@pytest.mark.parametrize(
    "package",
    [TeamsPackage(team_roles=TEAM_ROLES, pages=False), TeamsPackage(roles=TEAM_ROLES)],
)
async def test_an_app_can_do_without_the_pages(database: str, package: TeamsPackage) -> None:
    async with open_pages(database, package) as client:
        with client.acting_as(await add_user()):
            for path in ("/teams", "/teams/new", "/join", "/vendor/teams/teams.css"):
                (await client.get(path)).assert_not_found()


@pytest.mark.parametrize(
    "home", ["teams", "//evil.example", "/\\evil.example", "https://evil.example", "/{slug}", ""]
)
async def test_a_home_outside_the_app_stops_it(home: str) -> None:
    package = TeamsPackage(team_roles=TEAM_ROLES, home=home)
    with pytest.raises(StartupError, match="home="):
        async with open_pages("sqlite+aiosqlite:///:memory:", package):
            pass


@pytest.mark.parametrize("action", ["/join", "/join/decline"])
async def test_an_account_that_cannot_be_a_member_is_told(client: Browser, action: str) -> None:
    team, users = await new_team()
    guest = await add_user(GUEST)
    with client.fake_mail() as mail:
        await invite(team, GUEST, "member", by=users["olga"])
        link = await link_to(client, mail)
    await forget_created_at(guest)
    with client.acting_as(guest):
        told = await answer(client, link, action)
    told.assert_ok().assert_see_text("Your account can't join or own a team yet")
    assert len(await invitations_of(team)) == 1


async def test_a_guest_with_a_link_that_is_no_good_is_not_sent_on(client: Browser) -> None:
    fields = {"_token": token_in(await client.get("/login")), "token": "wrong", "to": "login"}
    sent = await client.post("/join/continue", data=fields)
    assert sent.assert_status(303).headers["location"] == "/join?token=wrong"
    (await client.get("/join?token=wrong")).assert_not_found().assert_dont_see("/logout")


async def test_a_guest_with_a_dead_link_is_sent_home(client: Browser) -> None:
    page = (await client.get("/join?token=nothing")).assert_not_found()
    page.assert_see_text("Back home").assert_dont_see("Your teams")
