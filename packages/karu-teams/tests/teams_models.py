"""Models of an app whose rows belong to teams, and helpers to fill them."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import replace

import sqlalchemy as sa
from karu import Options, db
from karu.auth import Authenticate, authorize
from karu.middleware import MiddlewareStacks
from karu.migrate import Migration
from karu.options import Routes
from karu.routing import Router
from karu.schema import Blueprint, Schema
from karu.session import EncryptCookies, StartSession
from karu.web import Request, Response, json_response
from pydantic import BaseModel
from sqlalchemy.orm import Mapped, mapped_column
from teams_app import Base, Browser, User, add_user, app_options

from karu_teams import (
    InTeam,
    Role,
    Team,
    TeamOwned,
    TeamsPackage,
    add_member,
    as_team,
    create_team,
    current_team,
    team_can,
)

ADMIN = Role("admin", "projects:edit", "members:manage")
MEMBER = Role("member", "projects:edit")
VIEWER = Role("viewer", "projects:read")
TEAM_ROLES = (ADMIN, MEMBER, VIEWER)


class Project(TeamOwned, Base):
    """A record of one team."""

    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]


class ProjectForm(BaseModel):
    name: str = "new"


def _define_projects(t: Blueprint) -> None:
    t.id()
    t.ulid("team_id").constrained("teams")
    t.string("name")


async def _create_projects(schema: Schema) -> None:
    await schema.create("projects", _define_projects)


async def projects(request: Request) -> Response:
    async with db.session(read_only=True) as session:
        names = (await session.scalars(sa.select(Project.name).order_by(Project.id))).all()
    return json_response({"team": current_team().name, "projects": list(names)})


async def store(request: Request) -> Response:
    """Saves a project as the README does."""
    await authorize(team_can("projects:edit"))
    form = await request.validate(ProjectForm)
    async with db.session() as session:
        session.add(Project(name=form.name))
    return json_response({}, status=201)


def routes(router: Router) -> None:
    team = router.prefix("/teams/{team}").middleware(Authenticate(), InTeam())
    team.get("/projects", projects)
    team.post("/projects", store)
    router.middleware(InTeam()).get("/open/{team}", projects)


def team_options(package: TeamsPackage | None = None, **settings: str) -> Options:
    """The app with roles in teams, and projects that belong to them."""
    options = app_options(package or TeamsPackage(team_roles=TEAM_ROLES), **settings)
    # The package's own migrations run first, so the app's can refer to the table of teams.

    def middleware(stacks: MiddlewareStacks) -> None:
        stacks.web.append(EncryptCookies(), StartSession())

    projects_table = Migration(name="m2_create_projects", up=_create_projects)
    return replace(
        options,
        migrations=(*options.migrations, projects_table),
        routes=Routes(web=routes),
        middleware=middleware,
    )


@asynccontextmanager
async def team_app(database: str) -> AsyncGenerator[Browser]:
    async with Browser(team_options(DB_URL=database)) as client, client.refresh_database():
        yield client


async def new_team(**roles: str) -> tuple[Team, dict[str, User]]:
    """A team of Olga, who owns it, and of others by name with their roles."""
    users = {"olga": await add_user("olga@example.com")}
    team = await create_team(users["olga"], "One")
    for name, role in roles.items():
        users[name] = await add_user(f"{name}@example.com")
        assert await add_member(team, users[name], role)
    return team, users


async def add_project(team: Team, name: str) -> Project:
    async with as_team(team), db.session() as session:
        session.add(project := Project(name=name))
    return project


async def names_in(team: Team) -> list[str]:
    async with as_team(team), db.session() as session:
        return list((await session.scalars(sa.select(Project.name).order_by(Project.id))).all())


async def delete_user(user: User) -> None:
    async with db.session() as session:
        await session.execute(sa.delete(User).where(User.id == user.id))


async def forget_created_at(user: User) -> None:
    """Leave the time of an account empty, as in one that was imported."""
    async with db.session() as session:
        await session.execute(sa.update(User).where(User.id == user.id).values(created_at=None))
