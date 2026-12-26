"""The teams of the app, for an operator who doesn't have to be in them."""

from __future__ import annotations

from typing import Annotated

import sqlalchemy as sa
from karu import db, orm
from karu.i18n import format_date, gettext_noop
from karu.i18n import gettext as _
from karu.web import Request, Response
from karu_admin import page, record_change
from pydantic import BaseModel, StringConstraints
from sqlalchemy.orm import Bundle

from karu_teams.admin.members import listed_member
from karu_teams.admin.shared import (
    PER_PAGE,
    TEAMS_PAGES,
    answer_404_if_gone,
    page_number,
    refused,
    team_of,
    to,
    without_nul,
)
from karu_teams.members import MAX_TEAM_NAME, rename_team
from karu_teams.models import Team, TeamMember

_MAX_SEARCH = 200
_MOST = 1000
"""The most members of one team that are counted."""


class TeamForm(BaseModel):
    name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_TEAM_NAME)
    ]


async def index(request: Request) -> Response:
    """List the teams, the newest first, with ``?q=`` to search and ``?page=``."""
    term = without_nul(request.query_params.get("q", "")).strip()[:_MAX_SEARCH]
    listed = Bundle("team", Team.name, Team.slug, Team.created_at, _size().label("size"))
    query = sa.select(listed).order_by(Team.id.desc())
    if term:
        matches = (column.icontains(term, autoescape=True) for column in (Team.name, Team.slug))
        query = query.where(sa.or_(*matches))
    async with db.session(read_only=True) as session:
        found = await orm.simple_paginate(
            session, query, page=page_number(request), per_page=PER_PAGE
        )
    rows = [
        {
            "name": row.name,
            "slug": row.slug,
            "size": _size_text(row.size),
            "created": format_date(row.created_at),
        }
        for row in found.items
    ]
    return await page("teams::admin/teams/index", {"teams": rows, "pages": found, "term": term})


async def show(request: Request) -> Response:
    """Show a team and a page of its members, those who joined first at the top."""
    team = await team_of(request)
    query = sa.select(TeamMember).where(TeamMember.team_id == team.id).order_by(TeamMember.id)
    async with db.session(read_only=True) as session:
        size = await session.scalar(sa.select(_size()).where(Team.id == team.id))
        found = await orm.simple_paginate(
            session, query, page=page_number(request), per_page=PER_PAGE
        )
    return await page(
        "teams::admin/teams/show",
        {
            "team": team,
            "size": _size_text(size or 0),
            "created": format_date(team.created_at),
            "members": [await listed_member(member) for member in found.items],
            "pages": found,
        },
    )


async def edit(request: Request) -> Response:
    """Ask for another name."""
    data = {"team": await team_of(request), "longest": MAX_TEAM_NAME}
    return await page("teams::admin/teams/edit", data)


async def update(request: Request) -> Response:
    """Rename a team. Its slug stays, so that links keep working."""
    team = await team_of(request)
    form = await request.validate(TeamForm)
    with answer_404_if_gone():
        try:
            async with db.session():
                if await rename_team(team, without_nul(form.name)):
                    changed = (gettext_noop("Name"),)
                    await record_change(
                        TEAMS_PAGES, gettext_noop("Changed a team"), team.name, fields=changed
                    )
        except ValueError as exc:  # nothing is left of a name of odd spaces
            raise refused(form, "name", _("Enter a name.")) from exc
    request.session.flash("admin_status", _("The team was saved."))
    return to(request, "teams.show", team.slug)


def _size() -> sa.ScalarSelect[int]:
    """Count the members of the team of the outer query, but not all of a very large one."""
    some = sa.select(TeamMember.id).where(TeamMember.team_id == Team.id).limit(_MOST + 1)
    counted = some.correlate(Team).subquery()
    return sa.select(sa.func.count()).select_from(counted).scalar_subquery()


def _size_text(size: int) -> str:
    return _("more than {n}", n=_MOST) if size > _MOST else str(size)
