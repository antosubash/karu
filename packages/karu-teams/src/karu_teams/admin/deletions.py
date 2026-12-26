"""Deleting a team."""

from __future__ import annotations

from karu import db
from karu.db import ForeignKeyViolationError
from karu.i18n import gettext as _
from karu.i18n import gettext_noop
from karu.web import Request, Response
from karu_admin import page, record_change

from karu_teams.admin.shared import TEAMS_PAGES, answer_404_if_gone, team_of, to
from karu_teams.members import TeamInUseError, delete_team


async def create(request: Request) -> Response:
    """Ask before a team is deleted."""
    return await page("teams::admin/teams/delete", {"team": await team_of(request)})


async def store(request: Request) -> Response:
    """Delete the team, unless records of the app still belong to it."""
    team = await team_of(request)
    try:
        with answer_404_if_gone():
            async with db.session():
                await delete_team(team)
                await record_change(TEAMS_PAGES, gettext_noop("Deleted a team"), team.name)
    except (TeamInUseError, ForeignKeyViolationError):  # the latter if the key is checked last
        request.session.flash(
            "admin_problem",
            _("The team still has records in the app, so it wasn't deleted. Delete those first."),
        )
        return to(request, "teams.show", team.slug)
    request.session.flash("admin_status", _("The team {name} is deleted.", name=team.name))
    return to(request, "teams.index")
