"""The page behind the link of an invitation. Only a form answers it: mail servers open links."""

from __future__ import annotations

from karu.auth import user as signed_in
from karu.i18n import gettext as _
from karu.web import ForbiddenError, Request, Response, redirect

from karu_teams.accounts import AccountError, address_key, address_of, is_unproven, user_with_id
from karu_teams.invitations import (
    Invitation,
    InvitationError,
    accept_invitation,
    decline_invitation,
    find_invitation,
)
from karu_teams.members import is_member
from karu_teams.pages.middleware import login_address
from karu_teams.pages.shared import (
    home_of,
    page,
    path_of,
    role_text,
    tell,
    to,
    unusable_account_text,
    verification_address,
)


async def show(request: Request) -> Response:
    """Ask whether to join, or say why this account can't."""
    token = request.query_params.get("token", "")
    if (invitation := await find_invitation(token)) is None:
        return await page("teams::join/gone", status=404)
    if (user := signed_in()) is None:
        return await page(
            "teams::join/guest",
            {
                "team": invitation.team,
                "email": invitation.email,
                "token": token,
                "can_sign_up": path_of("register") is not None,
            },
        )
    address = address_of(user)
    data = {"invitation": invitation, "team": invitation.team, "token": token, "address": address}
    if address is None or address_key(address) != invitation.email:
        return await page("teams::join/other_account", data)
    # A replica may not know yet that someone just verified their address.
    if is_unproven(user) and is_unproven(await user_with_id(user.auth_id())):
        return await _ask_to_verify(request, invitation)
    data["is_member"] = await is_member(invitation.team, user)
    return await page("teams::join/show", {**data, "role": role_text(invitation.role)})


async def create(request: Request) -> Response:
    """Send a guest to log in or sign up, and bring them back to the invitation afterwards.

    The next page greets them with the team, and its form has the invited address already.
    """
    token = await token_of(request)
    if (invitation := await find_invitation(token)) is None:
        return back_to(request, token)  # which says why
    target = (await request.form()).get("to")
    address = path_of("register") if target == "register" else None
    request.session.put("url.intended", request.app.urls.route_path("teams.join.show", token=token))
    request.session.flash_input({"email": invitation.email})
    message = _(
        "To join the team {name}, continue with {email}.",
        name=invitation.team.name,
        email=invitation.email,
    )
    tell(request, "status", message)
    return redirect(address or login_address(), status=303)


async def store(request: Request) -> Response:
    """Join the team."""
    token = await token_of(request)
    try:
        team = await accept_invitation(token, signed_in())
    except (InvitationError, ForbiddenError):
        return back_to(request, token)  # which says why
    except AccountError:
        return _tell_unusable(request, token)
    tell(request, "status", _("You are in the team {name} now.", name=team.name))
    return redirect(home_of(team), status=303)


async def destroy(request: Request) -> Response:
    """Decline the invitation."""
    token = await token_of(request)
    try:
        await decline_invitation(token, signed_in())
    except (InvitationError, ForbiddenError):
        return back_to(request, token)
    except AccountError:
        return _tell_unusable(request, token)
    tell(request, "status", _("You declined the invitation."))
    return to(request, "index")


async def token_of(request: Request) -> str:
    """Return the token that a form of this page sent."""
    token = (await request.form()).get("token")
    return token if isinstance(token, str) else ""


def back_to(request: Request, token: str) -> Response:
    return to(request, "join.show", token=token)


def _tell_unusable(request: Request, token: str) -> Response:
    tell(request, "error", unusable_account_text())
    return back_to(request, token)


async def _ask_to_verify(request: Request, invitation: Invitation) -> Response:
    """Send someone to the app's page for that, from where ``redirect_intended()`` leads back."""
    if (address := verification_address()) is None:
        return await page("teams::join/unverified", {"team": invitation.team})
    request.session.put("url.intended", request.full_url)
    message = _("Verify your email address to join the team {name}.", name=invitation.team.name)
    tell(request, "status", message)
    return redirect(address, status=303)
