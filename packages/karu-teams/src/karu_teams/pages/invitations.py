"""Inviting people to a team by mail, and what can be done with an open invitation."""

from __future__ import annotations

import math
from typing import Annotated

from karu.auth import user as signed_in
from karu.i18n import gettext as _
from karu.i18n import ngettext
from karu.validation import Email, field
from karu.web import ForbiddenError, NotFoundError, Request, Response, TooManyAttemptsError
from pydantic import BaseModel, StringConstraints

from karu_teams.accounts import is_unproven
from karu_teams.current import current_team
from karu_teams.forms import checked_role, refused, team_role_choices, without_nul
from karu_teams.invitations import (
    MAX_ADDRESS,
    AlreadyMemberError,
    InvitationError,
    cancel_invitation,
    invite,
    resend_invitation,
)
from karu_teams.members import assignable_roles
from karu_teams.pages.shared import own_rights, team_page, tell, to, verification_address
from karu_teams.roles import MAX_NAME
from karu_teams.settings import current_settings


class InviteForm(BaseModel):
    """Whom to invite, and the role that they get."""

    email: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_ADDRESS)
    ]
    role: Annotated[str, StringConstraints(max_length=MAX_NAME)]


async def create(_request: Request) -> Response:
    """Ask whom to invite."""
    team, rights = current_team(), await own_rights()
    if not rights.can_manage:
        raise ForbiddenError()
    user = signed_in()
    return await team_page(
        "teams::invitations/create",
        rights,
        {
            "roles": team_role_choices(await assignable_roles(team, user)),
            "longest": MAX_ADDRESS,
            "is_unproven": is_unproven(user),
            "verify_at": verification_address(),
        },
    )


async def store(request: Request) -> Response:
    """Mail an invitation."""
    team, user = current_team(), signed_in()
    form = await request.validate(InviteForm, field("email", Email()))
    role = checked_role(form, form.role, current_settings().team_roles)
    if is_unproven(user):
        raise refused(form, "email", _unproven_text())
    try:
        sent = await invite(team, form.email, role, by=user)
    except AlreadyMemberError as exc:
        raise refused(form, "email", _("This person is in the team already.")) from exc
    except TooManyAttemptsError as exc:
        raise refused(form, "email", _too_many_text(exc)) from exc
    except LookupError as exc:  # the team was deleted while this ran
        raise NotFoundError() from exc
    except ValueError as exc:
        raise refused(form, "email", _("Enter a valid email address.")) from exc
    tell(request, "status", _("We sent an invitation to {email}.", email=sent.email))
    return to(request, "members.index", team.slug)


async def update(request: Request) -> Response:
    """Mail a new link for an open invitation."""
    team, user = current_team(), signed_in()
    problem = _unproven_text() if is_unproven(user) else None
    if problem is None:
        try:
            await resend_invitation(team, _id_in(request), by=user)
        except AlreadyMemberError:
            problem = _("This person is in the team already.")
        except InvitationError:
            problem = _("The role of this invitation doesn't exist any more. Send a new one.")
        except TooManyAttemptsError as exc:
            problem = _too_many_text(exc)
        except LookupError:
            problem = _gone_text()
    if problem is None:
        tell(request, "status", _("We sent the invitation again. The old link doesn't work now."))
    else:
        tell(request, "error", problem)
    return to(request, "members.index", team.slug)


async def destroy(request: Request) -> Response:
    """Cancel an open invitation."""
    team = current_team()
    try:
        await cancel_invitation(team, _id_in(request), by=signed_in())
    except LookupError:
        tell(request, "error", _gone_text())
    else:
        tell(request, "status", _("The invitation is cancelled. Its link doesn't work any more."))
    return to(request, "members.index", team.slug)


def _id_in(request: Request) -> str:
    return without_nul(request.path_value("invitation"))


def _gone_text() -> str:
    return _("This invitation was answered or cancelled meanwhile.")


def _unproven_text() -> str:
    return _("Verify your own email address before you invite people.")


def _too_many_text(exc: TooManyAttemptsError) -> str:
    minutes = max(1, math.ceil((exc.retry_after or 0) / 60))
    return ngettext(
        "Too many invitations were sent. Try again in {n} minute.",
        "Too many invitations were sent. Try again in {n} minutes.",
        minutes,
    )
