"""Who may invite whom, and what an invitation is good for."""

from __future__ import annotations

import re
from collections.abc import AsyncGenerator
from datetime import timedelta
from typing import Any

import pytest
import sqlalchemy as sa
from karu import db
from karu.dates import now
from karu.testing import MailFake
from karu.web import ForbiddenError, TooManyAttemptsError
from teams_app import Browser, User, add_user
from teams_models import ADMIN, MEMBER, delete_user, new_team, team_app

from karu_teams import (
    AlreadyMemberError,
    InvitationError,
    Team,
    accept_invitation,
    add_member,
    cancel_invitation,
    change_role,
    create_team,
    decline_invitation,
    delete_team,
    find_invitation,
    invitations_of,
    invite,
    leave_team,
    members_of,
    remove_member,
    resend_invitation,
    team_role,
    teams_of,
)
from karu_teams.models import TeamInvitation

GUEST = "guest@example.com"


class Post:
    """The mails that went out, in a test with the app's mail held back."""

    def __init__(self, client: Browser, mail: MailFake) -> None:
        self.client = client
        self.mail = mail

    async def tokens(self, to: str = GUEST) -> list[str]:
        """Return what is in the links that this address got, oldest first."""
        await self.client.wait_background()
        texts = [
            message.text or ""
            for message in self.mail.queued_messages()
            if message.all_recipients() == (to,)
        ]
        return [re.findall(r"http://localhost/join\?token=([\w-]+)$", t, re.M)[0] for t in texts]


@pytest.fixture
async def post(database: str) -> AsyncGenerator[Post]:
    async with team_app(database) as client:
        with client.fake_mail() as mail:
            yield Post(client, mail)


async def _addresses(team: Team) -> list[str]:
    return [found.email for found in await invitations_of(team)]


async def test_someone_with_the_invited_address_joins(post: Post) -> None:
    team, users = await new_team(ann="admin")
    sent = await invite(team, " Guest@Example.com ", "member", by=users["ann"])
    assert (sent.email, sent.role, sent.is_expired) == (GUEST, MEMBER, False)
    left = sent.expires_at - now()
    assert timedelta(days=6, hours=23) < left <= timedelta(days=7)
    (token,) = await post.tokens()
    assert len(token) == 43  # 32 bytes
    found = await find_invitation(token)
    assert found is not None
    assert (found.id, found.team.id, found.inviter.id) == (sent.id, team.id, users["ann"].id)
    guest = await add_user(GUEST)
    joined = await accept_invitation(token, guest)
    assert joined.id == team.id
    assert await team_role(team, guest) == MEMBER
    assert await invitations_of(team) == ()
    assert await find_invitation(token) is None
    with pytest.raises(InvitationError):
        await accept_invitation(token, guest)


async def test_only_the_hash_of_the_token_is_stored_or_shown(post: Post) -> None:
    team, users = await new_team()
    sent = await invite(team, GUEST, "member", by=users["olga"])
    (token,) = await post.tokens()
    async with db.session() as session:
        stored = dict(
            (await session.execute(sa.text("SELECT * FROM teams_invitations"))).one()._mapping
        )
        row = (await session.scalars(sa.select(TeamInvitation))).one()
    assert len(stored["token_hash"]) == 64
    (mail,) = post.mail.queued()
    assert token in mail.url
    for text in (repr(stored), repr(sent), repr(row), repr(mail)):
        assert token not in text
    assert stored["token_hash"] not in repr(row) + repr(sent)
    assert await find_invitation(stored["token_hash"]) is None
    for wrong in ("", "x", token[:-1], token + "=", "\ud800", "\x00", "é" * 5000):
        assert await find_invitation(wrong) is None
        with pytest.raises(InvitationError):
            await accept_invitation(wrong, users["olga"])


async def test_only_who_manages_members_invites_and_to_no_higher_role(post: Post) -> None:
    team, users = await new_team(ann="admin", mia="member")
    stranger = await add_user("eve@example.com")
    await create_team(stranger, "Two")
    for by, role in (
        (users["mia"], "member"),
        (users["ann"], "owner"),
        (users["ann"], "viewer"),  # may do something that Ann may not
        (stranger, "member"),
        (None, "member"),
    ):
        with pytest.raises(ForbiddenError):
            await invite(team, GUEST, role, by=by)
    with pytest.raises(ValueError, match="no role 'boss' inside a team"):
        await invite(team, GUEST, "boss", by=users["olga"])
    assert await post.tokens() == []
    await invite(team, GUEST, "owner", by=users["olga"])
    (sent,) = await invitations_of(team)
    for attempt in (
        invite(team, GUEST, "member", by=users["ann"]),  # would replace that of an owner
        resend_invitation(team, sent.id, by=users["ann"]),
        cancel_invitation(team, sent.id, by=users["ann"]),
        cancel_invitation(team, sent.id, by=users["mia"]),
    ):
        with pytest.raises(ForbiddenError):
            await attempt
    guest = await add_user(GUEST)
    (token,) = await post.tokens()
    await accept_invitation(token, guest)
    assert [m.role.name for m in await members_of(team) if m.role] == [
        "owner",
        "admin",
        "member",
        "owner",
    ]


@pytest.mark.parametrize(
    "email",
    [
        "",
        "guest",
        "a b@example.com",
        "a@example.com, b@example.com",
        "G <a@example.com>",
        "a@example.com\nBcc: b@example.com",
        "a@example.com\u202e",
        f"{'a' * 250}@example.com",
    ],
)
async def test_what_is_no_address_is_refused(post: Post, email: str) -> None:
    team, users = await new_team()
    with pytest.raises(ValueError, match=r"[Aa]ddress"):
        await invite(team, email, "member", by=users["olga"])
    assert await invitations_of(team) == ()


async def test_nobody_else_can_use_an_invitation(post: Post) -> None:
    team, users = await new_team()
    await invite(team, "kim@example.com", "member", by=users["olga"])
    (token,) = await post.tokens("kim@example.com")
    # The first letter of the last one is the Kelvin sign, which is a "k" in lower case.
    for address in ("eve@example.com", "k\u0131m@example.com", "\u212aim@example.com"):
        other = await add_user(address)
        for attempt in (accept_invitation(token, other), decline_invitation(token, other)):
            with pytest.raises(ForbiddenError, match="another email address"):
                await attempt
    assert len(await invitations_of(team)) == 1
    kim = await add_user("KIM@example.com ")
    await accept_invitation(token, kim)
    assert await team_role(team, kim) == MEMBER


async def test_the_address_of_now_counts_and_must_be_verified(post: Post) -> None:
    team, users = await new_team()
    await invite(team, "JOSÉ@example.com", "member", by=users["olga"])
    (token,) = await post.tokens("josé@example.com")
    guest = await add_user("josé@example.com", is_verified=False)
    with pytest.raises(ForbiddenError, match="Verify"):
        await accept_invitation(token, guest)

    async def save(**values: Any) -> None:
        async with db.session() as session:
            await session.execute(sa.update(User).where(User.id == guest.id).values(**values))

    await save(is_verified=True, email="new@example.com")  # not in the object that is loaded
    with pytest.raises(ForbiddenError, match="another email address"):
        await accept_invitation(token, guest)
    await save(email="josé@example.com")
    await accept_invitation(token, guest)
    assert len(await teams_of(guest)) == 1


async def test_an_expired_invitation_is_listed_but_useless(post: Post) -> None:
    team, users = await new_team(ann="admin")
    await invite(team, GUEST, "owner", by=users["olga"])
    (token,) = await post.tokens()
    guest = await add_user(GUEST)
    post.client.travel(timedelta(days=7) - timedelta(seconds=1))
    assert await find_invitation(token) is not None
    post.client.travel(timedelta(seconds=1))
    assert await find_invitation(token) is None
    for attempt in (accept_invitation(token, guest), decline_invitation(token, guest)):
        with pytest.raises(InvitationError):
            await attempt
    (sent,) = await invitations_of(team)
    assert sent.is_expired
    await invite(team, GUEST, "member", by=users["ann"])  # an expired one is in nobody's way
    (sent,) = await invitations_of(team)
    assert (sent.role, sent.is_expired) == (MEMBER, False)


async def test_a_new_link_ends_the_old_one(post: Post) -> None:
    team, users = await new_team(ann="admin")
    first = await invite(team, GUEST, "member", by=users["ann"])
    post.client.travel(timedelta(days=8))
    await resend_invitation(team, first.id, by=users["olga"])
    (sent,) = await invitations_of(team)
    assert (sent.id, sent.inviter.id, sent.is_expired) == (first.id, users["olga"].id, False)
    second = await invite(team, GUEST, "admin", by=users["olga"])
    old, older, new = await post.tokens()
    assert await find_invitation(old) is None
    assert await find_invitation(older) is None
    found = await find_invitation(new)
    assert found is not None
    assert (found.id, found.role) == (second.id, ADMIN)
    with pytest.raises(LookupError, match="has no invitation"):
        await resend_invitation(team, first.id, by=users["olga"])
    await cancel_invitation(team, second.id, by=users["ann"])
    assert await find_invitation(new) is None
    assert await invitations_of(team) == ()


async def test_an_invitation_of_another_team_is_not_found(post: Post) -> None:
    team, users = await new_team()
    other = await create_team(users["olga"], "Two")
    sent = await invite(team, GUEST, "member", by=users["olga"])
    for attempt in (
        resend_invitation(other, sent.id, by=users["olga"]),
        cancel_invitation(other, sent.id, by=users["olga"]),
        *(cancel_invitation(team, odd, by=users["olga"]) for odd in ("", "a\0", "\ud800")),
    ):
        with pytest.raises(LookupError, match="has no invitation"):
            await attempt
    assert await invitations_of(other) == ()
    assert len(await post.tokens()) == 1
    await invite(other, GUEST, "viewer", by=users["olga"])  # one for each team
    assert len(await invitations_of(team)) == 1


async def test_someone_who_is_asked_can_say_no(post: Post) -> None:
    team, users = await new_team()
    await invite(team, GUEST, "member", by=users["olga"])
    (token,) = await post.tokens()
    guest = await add_user(GUEST, is_verified=False)
    await decline_invitation(token, guest)
    assert await invitations_of(team) == ()
    assert await teams_of(guest) == ()


async def test_a_member_is_not_invited_and_keeps_their_role(post: Post) -> None:
    team, users = await new_team(ann="admin")
    with pytest.raises(AlreadyMemberError):
        await invite(team, "Ann@example.com", "member", by=users["olga"])
    sent = await invite(team, GUEST, "member", by=users["olga"])
    (token,) = await post.tokens()
    guest = await add_user(GUEST)
    await add_member(team, guest, "admin")
    with pytest.raises(AlreadyMemberError):
        await resend_invitation(team, sent.id, by=users["olga"])
    await accept_invitation(token, guest)
    assert await team_role(team, guest) == ADMIN
    assert await invitations_of(team) == ()


async def test_who_is_removed_cannot_come_back_with_an_old_link(post: Post) -> None:
    team, users = await new_team()
    await invite(team, GUEST, "member", by=users["olga"])
    (token,) = await post.tokens()
    guest = await add_user(GUEST)
    await add_member(team, guest, "viewer")
    await remove_member(team, guest, by=users["olga"])
    with pytest.raises(InvitationError):
        await accept_invitation(token, guest)


async def test_removing_someone_looks_at_their_address_of_now(post: Post) -> None:
    """Who called had loaded them before they changed it."""
    team, users = await new_team(vic="viewer", ann="admin")
    async with db.session() as session:
        await session.execute(
            sa.update(User).where(User.id == users["vic"].id).values(email=GUEST),
            execution_options={"synchronize_session": False},
        )
    async with db.session() as session:
        await session.execute(sa.insert(TeamInvitation).values(**_invited(team, users["ann"])))
    await remove_member(team, users["vic"])
    assert await invitations_of(team) == ()


def _invited(team: Team, by: User) -> dict[str, Any]:
    """A row that stood before the member took this address."""
    return {
        "team_id": team.id,
        "email": GUEST,
        "role": "admin",
        "token_hash": "x",
        "invited_by": str(by.id),
        "expires_at": now() + timedelta(days=1),
    }


async def test_a_member_with_capitals_in_their_address_is_found(post: Post) -> None:
    team, users = await new_team()
    await add_member(team, await add_user("Cap@Example.com"), "viewer")
    with pytest.raises(AlreadyMemberError):
        await invite(team, "Cap@Example.com", "member", by=users["olga"])


async def test_inviting_does_not_tell_who_has_an_account(post: Post) -> None:
    team, users = await new_team()
    await add_user("known@example.com")
    known = await invite(team, "known@example.com", "member", by=users["olga"])
    unknown = await invite(team, "unknown@example.com", "member", by=users["olga"])
    assert (known.role, known.inviter.id) == (unknown.role, unknown.inviter.id)
    await post.client.wait_background()
    first, second = (message.text for message in post.mail.queued_messages())
    assert first is not None
    assert second is not None
    pattern = r"token=[\w-]+|(un)?known@"
    assert re.sub(pattern, "", first) == re.sub(pattern, "", second)


async def test_invitations_go_with_the_rights_of_who_sent_them(post: Post) -> None:
    team, users = await new_team(ann="admin", bob="admin", cleo="owner")
    ann, bob, cleo = users["ann"], users["bob"], users["cleo"]
    await invite(team, "a@example.com", "member", by=ann)
    await invite(team, "b@example.com", "member", by=bob)
    await invite(team, "c@example.com", "admin", by=cleo)
    await invite(team, "d@example.com", "owner", by=cleo)
    await invite(team, "e@example.com", "viewer", by=cleo)
    other = await create_team(ann, "Two")
    await invite(other, "a@example.com", "member", by=ann)

    await change_role(team, ann, "admin")  # as before
    assert len(await invitations_of(team)) == 5
    await change_role(team, cleo, "admin", by=users["olga"])  # may still give the role of c
    assert await _addresses(team) == ["a@example.com", "b@example.com", "c@example.com"]
    await change_role(team, ann, "member", by=users["olga"])
    assert await _addresses(team) == ["b@example.com", "c@example.com"]
    await remove_member(team, bob, by=users["olga"])
    assert await _addresses(team) == ["c@example.com"]
    await leave_team(team, cleo)
    assert await _addresses(team) == []
    assert await _addresses(other) == ["a@example.com"]
    (token, _) = await post.tokens("a@example.com")
    with pytest.raises(InvitationError):
        await accept_invitation(token, await add_user("a@example.com"))


async def test_a_role_that_the_code_dropped_is_not_given(post: Post) -> None:
    team, users = await new_team()
    sent = await invite(team, GUEST, "member", by=users["olga"])
    async with db.session() as session:
        await session.execute(sa.update(TeamInvitation).values(role="gone"))
    (token,) = await post.tokens()
    assert await find_invitation(token) is None
    with pytest.raises(InvitationError):
        await accept_invitation(token, await add_user(GUEST))
    with pytest.raises(InvitationError, match="no role 'gone'"):
        await resend_invitation(team, sent.id, by=users["olga"])
    (listed,) = await invitations_of(team)
    assert listed.role is None
    await cancel_invitation(team, sent.id, by=users["olga"])
    assert await invitations_of(team) == ()


async def test_a_deleted_account_is_no_inviter(post: Post) -> None:
    team, users = await new_team(ann="admin")
    await invite(team, GUEST, "member", by=users["ann"])
    await delete_user(users["ann"])
    (sent,) = await invitations_of(team)
    assert sent.inviter is None


async def test_a_deleted_team_takes_its_invitations_along(post: Post) -> None:
    team, users = await new_team()
    await invite(team, GUEST, "member", by=users["olga"])
    (token,) = await post.tokens()
    await delete_team(team)
    assert await find_invitation(token) is None
    with pytest.raises(InvitationError):
        await accept_invitation(token, await add_user(GUEST))


async def test_one_person_sends_only_so_many(post: Post) -> None:
    team, users = await new_team(ann="admin", mia="member")
    olga = users["olga"]
    for number in range(19):
        await invite(team, f"g{number}@example.com", "member", by=olga)
    for _attempt in range(30):  # by someone who may not, which costs the team nothing
        with pytest.raises(ForbiddenError):
            await invite(team, GUEST, "member", by=users["mia"])
    sent = await invite(team, GUEST, "member", by=olga)
    other = await create_team(olga, "Two")
    for attempt in (
        invite(team, "one-more@example.com", "member", by=olga),
        invite(other, "one-more@example.com", "member", by=olga),
        resend_invitation(team, sent.id, by=olga),
    ):
        with pytest.raises(TooManyAttemptsError) as refused:
            await attempt
        assert 3500 < (refused.value.retry_after or 0) <= 3600
    assert len(await invitations_of(team)) == 20
    assert len(await post.tokens()) == 1
    await invite(team, "one-more@example.com", "member", by=users["ann"])
    post.client.travel(timedelta(hours=1, seconds=1))
    await resend_invitation(team, sent.id, by=olga)
    assert len(await post.tokens()) == 2


async def test_one_team_sends_only_so_many(post: Post) -> None:
    team, users = await new_team(ann="admin", bob="admin", cleo="owner")
    people = [users["olga"], users["ann"], users["bob"]]
    for number in range(50):
        await invite(team, f"g{number}@example.com", "member", by=people[number // 20])
    with pytest.raises(TooManyAttemptsError):
        await invite(team, GUEST, "member", by=users["cleo"])
    assert await post.tokens() == []


async def test_the_command_forgets_what_expired_long_ago(post: Post) -> None:
    team, users = await new_team()
    await invite(team, "old@example.com", "member", by=users["olga"])
    post.client.travel(timedelta(days=30))
    await invite(team, "newer@example.com", "member", by=users["olga"])
    command = post.client.command()
    kept = (await command.run("teams:prune-invitations")).assert_success()
    assert "Deleted 0 expired" in kept.output
    post.client.travel(timedelta(days=7, seconds=1))
    gone = (await command.run("teams:prune-invitations")).assert_success()
    assert "Deleted 1 expired" in gone.output
    assert await _addresses(team) == ["newer@example.com"]
    post.client.travel(timedelta(seconds=1))
    (await command.run("teams:prune-invitations", "--days=0")).assert_success()
    assert await invitations_of(team) == ()
