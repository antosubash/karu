"""The team that the running code works for, and the models whose rows belong to one."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any

import sqlalchemy as sa
from karu import auth, current_unit, orm
from karu.middleware import Next
from karu.web import NotFoundError, Request, Response
from sqlalchemy.orm import Mapped, mapped_column

from karu_teams.members import is_member
from karu_teams.models import Team, reading

__all__ = ["InTeam", "TeamOwned", "as_team", "current_team", "find_team"]

#: With the unit of work it was chosen in. A job that a request starts has a unit of its own, and
#: must say itself which team it works for: in production it runs in another process.
_current: ContextVar[tuple[Any, Team] | None] = ContextVar("karu_teams_current", default=None)


def current_team() -> Team:
    """Return the team of this request, or of ``as_team()``. Without one it raises an error."""
    chosen = _current.get()
    if chosen is None or chosen[0] is not current_unit():
        raise orm.TenantError(
            "No team was chosen. Put InTeam() on the route, or use `async with as_team(...)`."
        )
    return chosen[1]


@asynccontextmanager
async def as_team(team: Team | str) -> AsyncGenerator[Team]:
    """Work for a team in this block, in a job, a command or a test. Takes a team or its id.

    It doesn't ask who is signed in, or whether they are in the team.
    """
    found = team if isinstance(team, Team) else await find_team(Team.id == team)
    if found is None:
        raise LookupError(f"There is no team with the id {team!r}.")
    token = _current.set((current_unit(), found))
    try:
        yield found
    finally:
        _current.reset(token)


class InTeam:
    """Middleware that takes the current team from the address: ``/teams/{team}/projects``.

    Put it after ``Authenticate()``. Whoever isn't in the team gets a 404, as for a team that
    doesn't exist. ``parameter`` is the name of the part of the path with the team's slug.
    """

    def __init__(self, parameter: str = "team") -> None:
        self._parameter = parameter

    async def handle(self, request: Request, next: Next) -> Response:
        slug = request.path_params.get(self._parameter)
        if slug is None:
            raise RuntimeError(
                f"InTeam() needs the team in the path of the route, such as "
                f"/teams/{{{self._parameter}}}/projects."
            )
        # PostgreSQL has no text with a NUL character.
        team = None if "\0" in slug else await find_team(Team.slug == slug)
        if team is None or not await is_member(team, auth.user()):
            raise NotFoundError()
        # Not reset: a streamed response is still being made after this returns.
        _current.set((current_unit(), team))
        return await next(request)


class TeamOwned(orm.TenantOwned, kw_only=True, eq=False, repr=False):
    """A model whose rows belong to a team: ``class Project(TeamOwned, Base)``.

    A session finds, changes and deletes only the rows of the current team, and a new row gets it.
    Without a current team it raises an error. Read "Rows of separate tenants" in Karu's guide on
    models for what this covers.
    """

    __tenant_column__ = "team_id"

    # Without a foreign key: the table of teams isn't in the metadata of the app's models. The
    # migration of the app gives it one, and that is what counts.
    team_id: Mapped[str] = mapped_column(sa.String(26), init=False)

    @classmethod
    def current_tenant(cls) -> str:
        """Return the id of the current team."""
        return current_team().id


async def find_team(condition: sa.ColumnElement[bool]) -> Team | None:
    async with reading() as session:
        return (await session.scalars(sa.select(Team).where(condition))).one_or_none()
