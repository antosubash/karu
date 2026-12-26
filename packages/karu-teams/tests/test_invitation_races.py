"""Several people who answer, send and cancel invitations at the same moment.

On a file, because SQLite in memory has a single connection, and without ``refresh_database()``,
whose one transaction would put them in a row.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from datetime import timedelta
from functools import partial
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from karu import db
from karu.dates import now
from karu.testing import MailFake, postgres_schema
from karu.web import ForbiddenError
from teams_app import Browser, User, add_user
from teams_models import new_team, team_options

from karu_teams import (
    InvitationError,
    Team,
    accept_invitation,
    add_member,
    cancel_invitation,
    change_role,
    create_team,
    delete_team,
    invitations_of,
    invite,
    leave_team,
    members_of,
    remove_member,
    resend_invitation,
)
from karu_teams.invitations import forget_expired_before
from karu_teams.models import TeamInvitation
from karu_teams.rows import lock

GUEST = "guest@example.com"


class Race:
    """A team on a database with several connections."""

    def __init__(self, client: Browser, mail: MailFake, team: Team, users: dict[str, User]) -> None:
        self.client = client
        self.mail = mail
        self.team = team
        self.users = users

    async def run(self, *works: Callable[[], Awaitable[Any]]) -> list[Any]:
        """Start all at once, each as a request of its own. Return their results or errors."""

        async def one(work: Callable[[], Awaitable[Any]]) -> Any:
            async with self.client.app.scope():
                return await work()

        return await asyncio.gather(*map(one, works), return_exceptions=True)

    async def token(self) -> str:
        await self.client.wait_background()
        text = self.mail.queued_messages()[-1].text or ""
        return text.partition("token=")[2].split()[0]


@pytest.fixture(params=["sqlite", "postgresql"])
async def race(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncGenerator[Race]:
    async def start(url: str) -> AsyncGenerator[Race]:
        async with Browser(team_options(DB_URL=url)) as client:
            (await client.command().run("migrate")).assert_success()
            with client.fake_mail() as mail:
                async with client.app.scope():
                    team, users = await new_team(ann="admin")
                    users["guest"] = await add_user(GUEST)
                    yield Race(client, mail, team, users)

    if request.param == "sqlite":
        async for each in start(f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"):
            yield each
        return
    async with postgres_schema() as url:
        async for each in start(url):
            yield each


async def test_clicks_at_once_make_one_member(race: Race) -> None:
    await invite(race.team, GUEST, "member", by=race.users["olga"])
    token, guest = await race.token(), race.users["guest"]
    done = await race.run(*[lambda: accept_invitation(token, guest)] * 5)
    assert sorted(type(each).__name__ for each in done) == ["InvitationError"] * 4 + ["Team"]
    assert len(await members_of(race.team)) == 3


async def test_an_answer_and_a_cancel_or_a_new_link(race: Race) -> None:
    team, olga, guest = race.team, race.users["olga"], race.users["guest"]
    for change in (cancel_invitation, resend_invitation) * 3:
        sent = await invite(team, GUEST, "member", by=olga)
        token = await race.token()
        accepted, changed = await race.run(
            lambda token=token: accept_invitation(token, guest),
            lambda change=change, sent=sent: change(team, sent.id, by=olga),
        )
        if isinstance(accepted, InvitationError):
            assert changed is None
            assert len(await members_of(team)) == 2
        else:
            assert isinstance(changed, LookupError)
            await remove_member(team, guest)


async def test_the_same_address_is_invited_twice_at_once(race: Race) -> None:
    team = race.team
    done = await race.run(
        *(
            lambda name=name: invite(team, GUEST, "member", by=race.users[name])
            for name in ("olga", "ann") * 3
        )
    )
    assert [each for each in done if isinstance(each, BaseException)] == []
    (sent,) = await invitations_of(team)
    assert sent.id in {each.id for each in done}


async def test_who_loses_their_role_leaves_no_invitation(race: Race) -> None:
    team, olga, ann = race.team, race.users["olga"], race.users["ann"]
    for number in range(4):
        await change_role(team, ann, "admin")
        invited, demoted = await race.run(
            lambda number=number: invite(team, f"g{number}@example.com", "member", by=ann),
            lambda: change_role(team, ann, "member", by=olga),
        )
        assert demoted is True
        assert not isinstance(invited, BaseException) or isinstance(invited, ForbiddenError)
        assert await invitations_of(team) == ()


async def test_an_answer_while_the_team_is_deleted(race: Race) -> None:
    team, guest = race.team, race.users["guest"]
    await invite(team, GUEST, "member", by=race.users["olga"])
    token = await race.token()
    accepted, deleted = await race.run(
        lambda: accept_invitation(token, guest), lambda: delete_team(team)
    )
    assert deleted is None
    assert isinstance(accepted, Team | InvitationError)


async def test_an_invitation_that_is_sent_again_right_now_is_not_forgotten(race: Race) -> None:
    await invite(race.team, GUEST, "member", by=race.users["olga"])
    is_locked, later = asyncio.Event(), now() + timedelta(days=38)

    async def send_again() -> None:  # as resend_invitation() does it, but slowly
        async with db.session() as session:
            await lock(session, race.team)
            row = (await session.scalars(sa.select(TeamInvitation))).one()
            is_locked.set()
            await asyncio.sleep(0.2)
            row.expires_at = later + timedelta(days=7)

    async def forget() -> int:
        await is_locked.wait()
        return await forget_expired_before(later)

    assert await race.run(send_again, forget) == [None, 0]
    assert len(await invitations_of(race.team)) == 1


async def test_forgetting_and_leaving_several_teams_do_not_wait_for_each_other(race: Race) -> None:
    olga, ann = race.users["olga"], race.users["ann"]
    teams = [race.team] + [await create_team(olga, f"Team {number}") for number in range(5)]
    later = now() + timedelta(days=38)
    for team in teams:
        await add_member(team, ann, "admin")

    async def leave_all(order: int, holds: asyncio.Event) -> None:
        async with db.transaction():
            for team in teams[::order]:
                await leave_team(team, ann)
                if not holds.is_set():
                    holds.set()
                    await asyncio.sleep(0.1)

    async def forget(holds: asyncio.Event) -> int:
        await holds.wait()
        return await forget_expired_before(later)

    for order in (1, -1):
        for team in teams:
            await add_member(team, ann, "admin")
            await invite(team, GUEST, "member", by=olga)
        holds = asyncio.Event()
        done = await race.run(partial(leave_all, order, holds), partial(forget, holds))
        assert done == [None, len(teams)]
