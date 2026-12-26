"""Who is in a team, and what members may do to each other."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from karu import broadcast, db
from karu.testing import postgres_schema
from karu.web import ForbiddenError
from teams_app import Browser, User, add_user
from teams_models import (
    ADMIN,
    MEMBER,
    TEAM_ROLES,
    VIEWER,
    Project,
    add_project,
    delete_user,
    new_team,
    team_app,
    team_options,
)

from karu_teams import (
    LastOwnerError,
    Role,
    Team,
    TeamInUseError,
    TeamsPackage,
    add_member,
    as_team,
    assignable_roles,
    change_role,
    create_team,
    delete_team,
    is_member,
    leave_team,
    members_of,
    remove_member,
    team_role,
    teams_of,
)
from karu_teams.models import TeamMember


@pytest.fixture
async def app(database: str) -> AsyncGenerator[Browser]:
    async with team_app(database) as client:
        yield client


async def _roles(team: Team) -> list[str | None]:
    return [None if m.role is None else m.role.name for m in await members_of(team)]


async def test_whoever_makes_a_team_owns_it(app: Browser) -> None:
    team, users = await new_team()
    role = await team_role(team, users["olga"])
    assert role is not None
    assert role.allows("anything")
    (member,) = await members_of(team)
    assert member.user.id == users["olga"].id


async def test_adding_someone_twice_changes_nothing(app: Browser) -> None:
    team, users = await new_team(mia="member")
    assert not await add_member(team, users["mia"], "admin")
    assert await team_role(team, users["mia"]) == MEMBER
    with pytest.raises(ValueError, match=r"no role 'boss' inside a team"):
        await add_member(team, await add_user(), "boss")


async def test_the_last_owner_stays(app: Browser) -> None:
    team, users = await new_team(ann="admin")
    olga, ann = users["olga"], users["ann"]
    for attempt in (
        leave_team(team, olga),
        remove_member(team, olga, by=olga),
        change_role(team, olga, "admin", by=olga),
    ):
        with pytest.raises(LastOwnerError):
            await attempt
    assert not await change_role(team, olga, "owner", by=olga)  # is one already
    assert await change_role(team, ann, "owner", by=olga)
    await leave_team(team, olga)
    assert await _roles(team) == ["owner"]
    assert await teams_of(olga) == ()


async def test_an_owner_whose_account_is_gone_does_not_count(app: Browser) -> None:
    team, users = await new_team(ann="owner")
    await delete_user(users["ann"])
    assert await _roles(team) == ["owner"]
    with pytest.raises(LastOwnerError):
        await leave_team(team, users["olga"])


async def test_nobody_gives_or_takes_more_than_they_have(app: Browser) -> None:
    team, users = await new_team(ann="admin", bob="admin", mia="member", vic="viewer")
    olga, ann, mia, vic = (users[name] for name in ("olga", "ann", "mia", "vic"))
    stranger = await add_user("eve@example.com")
    refused: list[Any] = [
        change_role(team, ann, "owner", by=ann),
        change_role(team, mia, "owner", by=ann),
        change_role(team, olga, "member", by=ann),
        remove_member(team, olga, by=ann),
        change_role(team, mia, "admin", by=mia),  # doesn't manage members
        remove_member(team, vic, by=mia),
        remove_member(team, vic, by=stranger),
        change_role(team, vic, "viewer", by=ann),  # may do something that Ann may not
        add_member(team, stranger, "owner", by=ann),
        add_member(team, stranger, "member", by=mia),
        change_role(team, vic, "owner", by=None),  # a guest, as auth.user() returns one
        remove_member(team, vic, by=None),
        add_member(team, stranger, "member", by=None),
    ]
    for attempt in refused:
        with pytest.raises(ForbiddenError):
            await attempt
    assert await _roles(team) == ["owner", "admin", "admin", "member", "viewer"]
    await change_role(team, mia, "admin", by=ann)
    assert await add_member(team, stranger, "member", by=ann)
    await remove_member(team, stranger, by=ann)
    await change_role(team, ann, "member", by=ann)
    assert await team_role(team, ann) == MEMBER
    assert await assignable_roles(team, ann) == ()
    assert await assignable_roles(team, users["bob"]) == (ADMIN, MEMBER)
    assert [role.name for role in await assignable_roles(team, olga)] == [
        "owner",
        "admin",
        "member",
        "viewer",
    ]
    with pytest.raises(LookupError, match="is not in the team"):
        await remove_member(team, stranger, by=olga)


async def test_the_rights_from_another_team_do_not_count(app: Browser) -> None:
    team, users = await new_team(mia="member")
    await create_team(users["mia"], "Two")
    with pytest.raises(ForbiddenError):
        await remove_member(team, users["olga"], by=users["mia"])


async def test_someone_who_is_removed_loses_everything_at_once(
    app: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed: list[Any] = []

    async def disconnect(user: Any) -> None:
        closed.append(user.email)

    monkeypatch.setattr(broadcast, "disconnect_user", disconnect)
    team, users = await new_team(mia="member")
    app.acting_as(users["mia"])
    (await app.get(f"/teams/{team.slug}/projects")).assert_ok()
    await change_role(team, users["mia"], VIEWER.name)
    (await app.post(f"/teams/{team.slug}/projects")).assert_forbidden()
    await remove_member(team, users["mia"])
    (await app.get(f"/teams/{team.slug}/projects")).assert_not_found()
    assert not await is_member(team, users["mia"])
    assert closed == ["mia@example.com"] * 2
    await delete_team(team)
    assert closed[2:] == ["olga@example.com"]


class _Disconnects:
    """Stands in for what tells the other servers to close the connections of a user."""

    def __init__(self) -> None:
        self.told: list[str] = []
        self.is_down = False

    async def __call__(self, user: str, channel: str | None) -> None:
        del channel
        if self.is_down:
            raise ConnectionError("Redis is down.")
        self.told.append(user)


@pytest.fixture
def disconnects(app: Browser, monkeypatch: pytest.MonkeyPatch) -> _Disconnects:
    stand_in = _Disconnects()
    monkeypatch.setattr(app.app.broadcaster.driver, "end_access", stand_in)
    return stand_in


@pytest.mark.usefixtures("app")
async def test_changing_a_role_again_closes_what_the_first_call_could_not(
    disconnects: _Disconnects,
) -> None:
    team, users = await new_team(mia="admin")
    disconnects.is_down = True
    with pytest.raises(ConnectionError):
        await change_role(team, users["mia"], "viewer")
    disconnects.is_down = False
    assert not await change_role(team, users["mia"], "viewer")
    assert len(disconnects.told) == 1


@pytest.mark.usefixtures("app")
async def test_a_team_that_stays_disconnects_nobody(disconnects: _Disconnects) -> None:
    team, _ = await new_team(mia="member")
    await add_project(team, "a")
    with pytest.raises(TeamInUseError):
        await delete_team(team)
    async with as_team(team), db.session() as session:
        await session.execute(sa.delete(Project))
    with pytest.raises(RuntimeError, match="undo"):
        async with db.transaction():
            await delete_team(team)
            raise RuntimeError("undo")
    assert disconnects.told == []
    async with db.transaction():
        await delete_team(team)
        assert disconnects.told == []
    assert len(disconnects.told) == 2


async def test_an_account_with_a_used_id_is_someone_else(app: Browser) -> None:
    team, users = await new_team(mia="member")
    async with db.session() as session:  # as SQLite gives out the id again
        await session.execute(
            sa.update(TeamMember)
            .where(TeamMember.user_id == str(users["mia"].id))
            .values(account_created_at="2001-01-01T00:00:00+00:00", role="admin")
        )
    assert not await is_member(team, users["mia"])
    assert await team_role(team, users["mia"]) is None
    assert await _roles(team) == ["owner"]
    with pytest.raises(LookupError):
        await remove_member(team, users["mia"])
    assert await add_member(team, users["mia"], "viewer")
    assert await team_role(team, users["mia"]) == VIEWER


async def test_a_role_that_the_code_dropped_gives_nothing(app: Browser) -> None:
    team, users = await new_team(mia="member")
    async with db.session() as session:
        await session.execute(
            sa.update(TeamMember).where(TeamMember.role == "member").values(role="gone")
        )
    assert await is_member(team, users["mia"])
    assert await team_role(team, users["mia"]) is None
    assert await _roles(team) == ["owner", None]
    app.acting_as(users["mia"])
    (await app.post(f"/teams/{team.slug}/projects")).assert_forbidden()
    await change_role(team, users["mia"], "viewer", by=users["olga"])


async def test_a_role_with_every_permission_is_still_no_owner(database: str) -> None:
    package = TeamsPackage(team_roles=(*TEAM_ROLES, Role("boss", "*")))
    async with Browser(team_options(package, DB_URL=database)) as c, c.refresh_database():
        team, users = await new_team(bo="boss", mia="member")
        with pytest.raises(ForbiddenError):
            await change_role(team, users["bo"], "owner", by=users["bo"])
        with pytest.raises(ForbiddenError):
            await remove_member(team, users["olga"], by=users["bo"])
        await change_role(team, users["mia"], "boss", by=users["bo"])


@pytest.mark.parametrize("kind", ["sqlite", "postgresql"])
async def test_two_owners_cannot_leave_at_the_same_moment(kind: str, tmp_path: Path) -> None:
    """On a file, because SQLite in memory has a single connection."""

    async def leave_together(url: str) -> None:
        # Without refresh_database(), whose one transaction would put them in a row.
        async with Browser(team_options(DB_URL=url)) as client:
            (await client.command().run("migrate")).assert_success()
            for _attempt in range(3):
                async with client.app.scope():
                    owners = [await add_user(f"{n}-{_attempt}@example.com") for n in range(4)]
                    team = await create_team(owners[0], "One")
                    for owner in owners[1:]:
                        await add_member(team, owner, "owner")

                async def leave(user: User, team: Team = team) -> None:
                    async with client.app.scope():
                        await leave_team(team, user)

                done = await asyncio.gather(*map(leave, owners), return_exceptions=True)
                assert [type(each) for each in done if each is not None] == [LastOwnerError]
                async with client.app.scope():
                    assert await _roles(team) == ["owner"]

    if kind == "sqlite":
        await leave_together(f"sqlite+aiosqlite:///{tmp_path / 'app.db'}")
        return
    async with postgres_schema() as url:
        await leave_together(url)


async def test_many_checks_at_once_do_not_wait_for_each_other(tmp_path: Path) -> None:
    """Each needs a connection for the user and one for the team, and the pool has a few."""

    class OwnUsers:
        async def find_by_id(self, user_id: Any) -> Any:
            async with db.session(read_only=True) as session:
                found = await session.get(User, int(user_id))
                await asyncio.sleep(0.01)
                return found

        async def find_by_email(self, email: str) -> Any:
            raise NotImplementedError

    url = f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    options = team_options(DB_URL=url, DB_POOL_SIZE="1", DB_MAX_OVERFLOW="1")
    async with Browser(replace(options, users=OwnUsers())) as client:
        (await client.command().run("migrate")).assert_success()
        async with client.app.scope():
            team, users = await new_team()

        async def ask() -> bool:
            async with client.app.scope():
                role = await team_role(team, users["olga"])
                return role is not None and await is_member(team, users["olga"])

        async with asyncio.timeout(5):
            assert all(await asyncio.gather(*(ask() for _ in range(30))))


async def test_members_of_batches_user_lookups(app: Browser) -> None:
    """Listing many members of a team must batch user lookups instead of N+1 queries."""
    team, _ = await new_team()
    for i in range(24):
        user = await add_user(f"member{i}@example.com")
        await add_member(team, user, "member")

    selects = 0

    def _count(
        _conn: Any,
        _cursor: Any,
        statement: str,
        *_rest: Any,
    ) -> None:
        nonlocal selects
        if statement.lstrip().upper().startswith("SELECT"):
            selects += 1

    from sqlalchemy import event

    engine = app.app.db.primary_engine.sync_engine
    event.listen(engine, "before_cursor_execute", _count)
    try:
        loaded = await members_of(team)
    finally:
        event.remove(engine, "before_cursor_execute", _count)

    assert len(loaded) == 25
    # 1 SELECT for teams_members + 1 batched IN SELECT for users
    assert selects <= 2
