"""The settings of a team: its name, and the ways to leave or delete it."""

from __future__ import annotations

from karu.auth import user as signed_in
from karu.i18n import gettext as _
from karu.web import NotFoundError, Request, Response

from karu_teams.current import current_team
from karu_teams.forms import TeamForm
from karu_teams.members import rename_team
from karu_teams.names import MAX_TEAM_NAME
from karu_teams.pages.shared import is_only_owner, own_rights, team_page, tell, to
from karu_teams.pages.teams import named


async def edit(_request: Request) -> Response:
    """Show what this member can do with the team."""
    rights = await own_rights()
    data = {"longest": MAX_TEAM_NAME, "is_only_owner": await is_only_owner(rights)}
    return await team_page("teams::settings/edit", rights, data)


async def update(request: Request) -> Response:
    """Rename the team. Its address stays, so that links keep working."""
    team = current_team()
    form = await request.validate(TeamForm)
    try:
        await rename_team(team, named(form), by=signed_in())
    except LookupError as exc:  # deleted while this ran
        raise NotFoundError() from exc
    tell(request, "status", _("The team was saved."))
    return to(request, "settings.edit", team.slug)
