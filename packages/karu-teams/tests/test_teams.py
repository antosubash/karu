"""Rows of teams, whose they are, and who gets to them."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from karu import StartupError, auth, db, orm
from karu.auth import ApiToken, allows, with_user
from karu.errors import ValidationError
from karu.testing.contracts import contract_tenant_owned
from karu.validation import Exists, Unique, field, validate
from pydantic import BaseModel
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from teams_app import ROLES, Base, Browser, OtherUsers, add_user
from teams_models import (
    TEAM_ROLES,
    Project,
    add_project,
    delete_user,
    names_in,
    team_app,
    team_options,
)

from karu_teams import (
    Role,
    Team,
    TeamInUseError,
    TeamOwned,
    TeamsPackage,
    add_member,
    all_teams,
    as_team,
    assignable_roles,
    create_team,
    current_team,
    delete_team,
    grant_role,
    is_member,
    members_of,
    rename_team,
    roles_of,
    team_can,
    team_role,
    teams_of,
)
from karu_teams.access import revoke_lost_role
from karu_teams.names import checked_team_name
from karu_teams.testing import contract_team_models


class Form(BaseModel):
    """Whatever the rules of a test check."""

    project: int = 0
    name: str = ""


@pytest.fixture
async def app(database: str) -> AsyncGenerator[Browser]:
    async with team_app(database) as client:
        yield client


async def test_the_contract_of_rows_that_are_kept_apart(app: Browser) -> None:
    user = await add_user()
    one, two = await create_team(user, "One"), await create_team(user, "Two")
    teams = {team.id: team for team in (one, two)}

    class Use:
        """Makes the current team a block of plain ``with``, as the contract wants it."""

        def __init__(self, key: str) -> None:
            self.block = as_team(teams[key])

        def __enter__(self) -> None:
            _finish(self.block.__aenter__())

        def __exit__(self, *_: object) -> None:
            _finish(self.block.__aexit__(None, None, None))

    await contract_tenant_owned(
        app.app.db, lambda: Project(name="a"), lambda key: Use(key), (one.id, two.id)
    )


def _finish(work: Any) -> None:
    """Run a coroutine that waits for nothing."""
    with pytest.raises(StopIteration):
        work.send(None)


async def test_each_team_finds_its_own_rows(app: Browser) -> None:
    user = await add_user()
    one, two = await create_team(user, "One"), await create_team(user, "Two")
    await add_project(one, "a")
    await add_project(two, "b")
    assert await names_in(one) == ["a"]
    assert await names_in(two) == ["b"]
    with all_teams():
        async with db.session() as session:
            assert len((await session.scalars(sa.select(Project))).all()) == 2


async def test_without_a_team_nothing_is_read_or_written(app: Browser) -> None:
    with pytest.raises(orm.TenantError, match="No team was chosen"):
        current_team()
    with pytest.raises(orm.TenantError):
        async with db.session() as session:
            await session.scalars(sa.select(Project))
    with pytest.raises(orm.TenantError):
        async with db.session() as session:
            session.add(Project(name="a"))


async def test_form_rules_look_inside_the_team(app: Browser) -> None:
    user = await add_user()
    one, two = await create_team(user, "One"), await create_team(user, "Two")
    project = await add_project(one, "a")
    exists = (field("project", Exists(Project, column="id")),)
    unique = (field("name", Unique(Project)),)
    async with as_team(two):
        await validate(Form, {"name": "a"}, *unique)
        with pytest.raises(ValidationError):
            await validate(Form, {"project": project.id}, *exists)
    async with as_team(one):
        await validate(Form, {"project": project.id}, *exists)
        with pytest.raises(ValidationError):
            await validate(Form, {"name": "a"}, *unique)


async def test_the_address_chooses_the_team(app: Browser) -> None:
    ada = await add_user()
    sam = await add_user("sam@example.com")
    one, two = await create_team(ada, "One"), await create_team(sam, "Two")
    await add_project(one, "a")
    await add_project(two, "b")
    app.acting_as(ada)
    page = await app.get(f"/teams/{one.slug}/projects")
    assert page.assert_ok().json() == {"team": "One", "projects": ["a"]}
    for slug in (two.slug, "nobody-12345678", one.id, one.slug.upper()):
        (await app.get(f"/teams/{slug}/projects")).assert_not_found()
        (await app.post(f"/teams/{slug}/projects")).assert_not_found()
    (await app.get("/teams/%00/projects")).assert_status(400)
    (await app.post("/teams/%00/projects")).assert_status(400)
    assert await names_in(two) == ["b"]


async def test_a_guest_sees_no_team(app: Browser) -> None:
    team = await create_team(await add_user(), "One")
    (await app.get(f"/open/{team.slug}")).assert_not_found()
    with with_user(ApiToken("1", "ci", ("*",))):
        assert await teams_of(auth.user()) == ()


async def test_two_requests_at_once_keep_their_teams(app: Browser) -> None:
    user = await add_user()
    teams = [await create_team(user, name) for name in ("One", "Two")]
    for team in teams:
        await add_project(team, team.name)
    app.acting_as(user)
    pages = await asyncio.gather(*(app.get(f"/teams/{t.slug}/projects") for t in teams * 4))
    assert [page.json()["projects"] for page in pages] == [[t.name] for t in teams * 4]


async def test_looking_at_a_team_waits_for_nobody(tmp_path: Path) -> None:
    """SQLite lets one session write at a time, and others read meanwhile."""
    options = team_options(DB_URL=f"sqlite+aiosqlite:///{tmp_path / 'app.db'}")
    async with Browser(options) as client:
        (await client.command().run("migrate")).assert_success()
        async with client.app.scope():
            team = await create_team(user := await add_user(), "One")
        client.acting_as(user)

        async def look() -> None:
            async with client.app.scope():
                assert await is_member(team, user)
                assert await team_role(team, user) is not None
                assert len(await teams_of(user)) == len(await members_of(team)) == 1
            (await client.get(f"/teams/{team.slug}/projects")).assert_ok()

        async with client.app.scope(), db.session() as session:
            await session.execute(sa.update(Team).values(name="Two"))
            await asyncio.wait_for(asyncio.create_task(look()), timeout=2)


@pytest.mark.parametrize("own", [False, True])
async def test_a_replica_that_is_behind_is_not_asked(tmp_path: Path, own: bool) -> None:
    """It could still have someone who was just removed, or not know a new team."""
    main, replica = (f"sqlite+aiosqlite:///{tmp_path / name}" for name in ("app.db", "old.db"))
    async with Browser(team_options(DB_URL=replica)) as client:
        (await client.command().run("migrate")).assert_success()
    package = TeamsPackage(roles=ROLES, team_roles=TEAM_ROLES)
    options = team_options(package, DB_URL=main, DB_READ_URLS=replica)
    if own:  # it is asked for every user, and ModelUsers only for some
        options = replace(options, users=OtherUsers())
    async with Browser(options) as client:
        (await client.command().run("migrate")).assert_success()
        async with client.app.scope():
            team = await create_team(user := await add_user(), "One")
        async with client.app.scope():
            assert await is_member(team, user)
            assert len(await teams_of(user)) == len(await members_of(team)) == 1
            assert await team_role(team, user) is not None
            assert await assignable_roles(team, user)
        async with client.app.scope():
            await create_team(user, "Two")
        async with client.app.scope():
            await grant_role(user, "staff")
        granted = await client.command().run("teams:grant", "ada@example.com", "editor")
        granted.assert_success()
        async with client.app.scope():
            assert not await revoke_lost_role("ada@example.com", "staff")
            assert len(await roles_of(user)) == 2


async def test_a_role_counts_in_its_own_team(app: Browser) -> None:
    ada = await add_user()
    sam = await add_user("sam@example.com")
    one, two = await create_team(ada, "One"), await create_team(ada, "Two")
    await add_member(one, sam, "member")
    await add_member(two, sam, "viewer")
    app.acting_as(sam)
    (await app.post(f"/teams/{one.slug}/projects")).assert_status(201)
    (await app.post(f"/teams/{two.slug}/projects")).assert_forbidden()
    assert (await names_in(one), await names_in(two)) == (["new"], [])
    with with_user(ada):
        async with as_team(one):
            assert await allows(team_can("members:manage"))
            with pytest.raises(ValueError, match=r"No role names the permission 'projects:edti'"):
                await allows(team_can("projects:edti"))
        with pytest.raises(orm.TenantError):
            await allows(team_can("projects:edit"))


async def test_the_team_of_a_block_ends_with_it(app: Browser) -> None:
    user = await add_user()
    one, two = await create_team(user, "One"), await create_team(user, "Two")
    async with as_team(one):
        async with as_team(two.id) as inner:
            assert inner.id == current_team().id == two.id
        assert current_team() is one
        async with app.app.scope():  # as a job has one, which must name its team itself
            with pytest.raises(orm.TenantError):
                current_team()
    with pytest.raises(LookupError, match="no team with the id 'x'"):
        async with as_team("x"):
            pass


async def test_a_team_keeps_its_address_when_its_name_changes(app: Browser) -> None:
    user = await add_user()
    team = await create_team(user, "  Ümlaut   & Co ")
    slug = team.slug
    assert team.name == "Ümlaut & Co"
    assert slug.startswith("umlaut-co-")
    await rename_team(team, "Other")
    (found,) = await teams_of(user)
    assert (found.team.name, found.team.slug, team.name) == ("Other", slug, "Other")
    assert not await rename_team(team, " Other ")
    assert (await create_team(user, "日本" * 50)).slug != (await create_team(user, "日本")).slug
    for name in ("", "  ", "x" * 101):
        with pytest.raises(ValueError, match="1 to 100 characters"):
            await create_team(user, name)


async def test_a_team_with_records_is_not_deleted(app: Browser) -> None:
    user = await add_user()
    team = await create_team(user, "One")
    await add_project(team, "a")
    with pytest.raises(TeamInUseError, match="still has records"):
        await delete_team(team)
    assert len(await teams_of(user)) == 1
    async with as_team(team), db.session() as session:
        await session.execute(sa.delete(Project))
    await delete_team(team)
    assert await teams_of(user) == ()
    with pytest.raises(LookupError, match="doesn't exist any more"):
        await delete_team(team)
    async with db.session() as session:
        assert (await session.scalars(sa.select(Team))).all() == []


async def test_a_deleted_account_takes_nothing_along(app: Browser) -> None:
    user = await add_user()
    await create_team(user, "One")
    await delete_user(user)
    later = await add_user("eve@example.com")
    assert await teams_of(later) == ()


async def test_the_owner_is_not_for_the_app_to_define() -> None:
    package = TeamsPackage(team_roles=(Role("owner", "a"),))
    with pytest.raises(StartupError, match="can't have a role named 'owner'"):
        async with Browser(team_options(package)):
            pass


def test_the_check_of_an_apps_models() -> None:
    contract_team_models(Base)

    class Other(orm.Model, DeclarativeBase):
        pass

    with pytest.raises(AssertionError, match="Are all of them imported"):
        contract_team_models(Other)

    class Card(TeamOwned, Other):
        __tablename__ = "cards"
        id: Mapped[int] = mapped_column(primary_key=True, init=False)

    class Line(Other):
        __tablename__ = "lines"
        id: Mapped[int] = mapped_column(primary_key=True, init=False)
        card_id: Mapped[int] = mapped_column(sa.ForeignKey("cards.id"))

    class Forgotten(Other):
        __tablename__ = "forgotten"
        id: Mapped[int] = mapped_column(primary_key=True, init=False)
        team_id: Mapped[str]

    class Owner(Other):
        __tablename__ = "owners"
        id: Mapped[int] = mapped_column(primary_key=True, init=False)
        group: Mapped[str] = mapped_column(sa.ForeignKey("teams.id"))

    class Short(Other):
        __tablename__ = "shorts"
        id: Mapped[str] = mapped_column(sa.ForeignKey("teams"), primary_key=True, init=False)

    class Unrelated(Other):
        __tablename__ = "unrelated"
        id: Mapped[int] = mapped_column(primary_key=True, init=False)
        country: Mapped[str] = mapped_column(sa.ForeignKey("countries"))
        coach: Mapped[str] = mapped_column(sa.ForeignKey("coaches.teams"))

    with pytest.raises(AssertionError) as caught:
        contract_team_models(Other)
    problems = str(caught.value).splitlines()[1:]
    assert [line.split()[1] for line in problems] == ["Forgotten", "Line", "Owner", "Short"]
    contract_team_models(Other, exempt=(Forgotten, Line, Owner, Short))


@pytest.mark.parametrize(
    "name",
    [
        "\U0001f3f4\U000e0067\U000e0062\U000e0077\U000e006c\U000e0073\U000e007f Cymru",  # a flag
        "Team \U0001fae9",  # newer than some versions of Python
        "\u05e6\u05d5\u05d5\u05ea C++\u200f",
        "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645",
        "\u2764\ufe0f",
    ],
)
def test_a_name_in_any_script_stays_as_it_is(name: str) -> None:
    assert checked_team_name(name) == name


def test_a_name_loses_what_turns_the_text_around_it() -> None:
    assert checked_team_name(" Bl\u202eue\x00 \n\u2028 Sky ") == "Blue Sky"
