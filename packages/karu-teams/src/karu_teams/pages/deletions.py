"""Deleting a team, which only an owner can."""

from __future__ import annotations

from karu.auth import user as signed_in
from karu.i18n import gettext as _
from karu.web import ForbiddenError, NotFoundError, Request, Response

from karu_teams.current import current_team
from karu_teams.members import TeamInUseError, delete_team
from karu_teams.pages.shared import own_rights, team_page, tell, to


async def create(_request: Request) -> Response:
    """Ask before the team is deleted."""
    rights = await own_rights()
    if not rights.is_owner:
        raise ForbiddenError()
    return await team_page("teams::settings/delete", rights)


async def store(request: Request) -> Response:
    """Delete the team, unless records of the app still belong to it."""
    team = current_team()
    try:
        await delete_team(team, by=signed_in())
    except TeamInUseError:
        message = _(
            "The team still has records in the app, so it wasn't deleted. Delete those first."
        )
        tell(request, "error", message)
        return to(request, "settings.edit", team.slug)
    except LookupError as exc:  # deleted while this ran
        raise NotFoundError() from exc
    tell(request, "status", _("The team {name} is deleted.", name=team.name))
    return to(request, "index")
