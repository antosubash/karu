"""The teams of whoever is signed in, and making one."""

from __future__ import annotations

from karu.auth import allows, authorize
from karu.auth import user as signed_in
from karu.i18n import gettext as _
from karu.web import Request, Response, redirect

from karu_teams.accounts import is_unproven
from karu_teams.forms import TeamForm, refused, without_nul
from karu_teams.members import MAX_TEAM_NAME, create_team, teams_of
from karu_teams.pages.shared import home_of, page, role_text, tell, verification_address
from karu_teams.settings import current_settings


async def index(_request: Request) -> Response:
    """List the teams with the own role in each."""
    user = signed_in()
    mine = await teams_of(user)
    can_create = await allows(current_settings().can_create)
    return await page(
        "teams::teams/index",
        {
            "my_teams": mine,
            "rows": [
                {"team": one.team, "role": role_text(one.role), "home": home_of(one.team)}
                for one in mine
            ],
            "can_create": can_create,
            "is_unproven": not can_create and is_unproven(user),
            "verify_at": verification_address(),
        },
    )


async def create(_request: Request) -> Response:
    """Ask for the name of a new team."""
    await authorize(current_settings().can_create)
    return await page("teams::teams/create", {"longest": MAX_TEAM_NAME})


async def store(request: Request) -> Response:
    """Make a team, whose owner is whoever is signed in."""
    await authorize(current_settings().can_create)
    form = await request.validate(TeamForm)
    team = await create_team(signed_in(), named(form))
    tell(request, "status", _("The team {name} is ready.", name=team.name))
    return redirect(home_of(team), status=303)


def named(form: TeamForm) -> str:
    """Return the name that someone typed, or say in the form that nothing is left of it."""
    if not (name := " ".join(without_nul(form.name).split())):
        raise refused(form, "name", _("Enter a name."))
    return name
