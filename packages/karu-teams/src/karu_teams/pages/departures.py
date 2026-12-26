"""Leaving a team, which everyone can but its last owner."""

from __future__ import annotations

from karu.auth import user as signed_in
from karu.i18n import gettext as _
from karu.web import NotFoundError, Request, Response

from karu_teams.current import current_team
from karu_teams.members import LastOwnerError, leave_team
from karu_teams.pages.shared import is_only_owner, own_rights, team_page, tell, to


async def create(_request: Request) -> Response:
    """Ask before someone leaves, or say why the only owner can't."""
    rights = await own_rights()
    data = {"is_only_owner": await is_only_owner(rights)}
    return await team_page("teams::settings/leave", rights, data)


async def store(request: Request) -> Response:
    """Take whoever is signed in out of the team."""
    team = current_team()
    try:
        await leave_team(team, signed_in())
    except LastOwnerError:
        message = _(
            "You are the only owner of this team. Make someone else an owner first, or delete "
            "the team."
        )
        tell(request, "error", message)
        return to(request, "settings.edit", team.slug)
    except LookupError as exc:  # someone else was faster
        raise NotFoundError() from exc
    tell(request, "status", _("You left the team {name}.", name=team.name))
    return to(request, "index")
