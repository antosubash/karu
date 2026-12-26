"""The people in a team: who they are, and changing or removing one."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from karu import orm
from karu.auth import user as signed_in
from karu.i18n import format_date
from karu.i18n import gettext as _
from karu.web import ForbiddenError, NotFoundError, Request, Response

from karu_teams.accounts import owner_of
from karu_teams.current import current_team
from karu_teams.forms import (
    PER_PAGE,
    AccountForm,
    checked_role,
    label_of,
    page_number,
    team_role_choices,
    without_nul,
)
from karu_teams.invitations import Invitation, invitations_of
from karu_teams.members import (
    LastOwnerError,
    assignable_roles,
    change_role,
    remove_member,
)
from karu_teams.models import Team, TeamMember, reading
from karu_teams.pages.shared import (
    Rights,
    is_only_owner,
    name_of,
    own_rights,
    role_text,
    team_page,
    tell,
    to,
)
from karu_teams.rows import covers, living, stored_row
from karu_teams.settings import current_settings


class RoleForm(AccountForm):
    role: str = ""


@dataclass(frozen=True, slots=True)
class ListedMember:
    """Someone in the team as the pages show them."""

    user: Any
    user_id: str
    since: str
    address: str
    """The address, or the id of someone without one."""

    name: str
    """What the user model has as ``name``, or nothing."""

    role_name: str
    role: str
    joined: str
    is_self: bool
    can_change: bool


async def index(request: Request) -> Response:
    """List the members, and for those who manage them also the open invitations."""
    team, rights = current_team(), await own_rights()
    query = sa.select(TeamMember).where(TeamMember.team_id == team.id).order_by(TeamMember.id)
    async with reading() as session:
        found = await orm.simple_paginate(
            session, query, page=page_number(request), per_page=PER_PAGE
        )
    invitations = await invitations_of(team) if rights.can_manage else ()
    return await team_page(
        "teams::members/index",
        rights,
        {
            "members": [_listed(row, user, rights) for row, user in await living(found.items)],
            "pages": found,
            "invitations": [_invitation(one, rights) for one in invitations],
        },
    )


async def edit(request: Request) -> Response:
    """Show what can be done with the member with the id ``?user=``."""
    team, rights = current_team(), await own_rights()
    member = await _find(team, request.query_params.get("user", ""), rights)
    if member is None:
        raise NotFoundError() if rights.can_manage else ForbiddenError()
    if not member.can_change:
        raise ForbiddenError()
    roles = team_role_choices(await assignable_roles(team, signed_in()))
    # Their own role can't change while nobody else owns the team, so the page says that.
    only_owner = member.is_self and await is_only_owner(rights)
    data = {"member": member, "roles": roles, "only_owner": only_owner}
    return await team_page("teams::members/edit", rights, data)


async def update(request: Request) -> Response:
    """Give a member another role."""
    team, rights = current_team(), await own_rights()
    form = await request.validate(RoleForm)
    if (member := await _find(team, form.user, rights, form)) is None:
        return _gone(request, team)
    role = checked_role(form, form.role, current_settings().team_roles)
    try:
        await change_role(team, member.user, role, by=signed_in())
    except LastOwnerError:
        return _keep_owner(request, team, member)
    except LookupError:
        return _gone(request, team)
    tell(request, "status", _("The role of {email} was saved.", email=member.address))
    return to(request, "members.index", team.slug)


async def destroy(request: Request) -> Response:
    """Take a member out of the team. The account stays."""
    team, rights = current_team(), await own_rights()
    form = await request.validate(AccountForm)
    if (member := await _find(team, form.user, rights, form)) is None:
        return _gone(request, team)
    try:
        await remove_member(team, member.user, by=signed_in())
    except LastOwnerError:
        return _keep_owner(request, team, member)
    except LookupError:
        return _gone(request, team)
    if member.is_self:  # who can't open the pages of the team any more
        tell(request, "status", _("You left the team {name}.", name=team.name))
        return to(request, "index")
    tell(request, "status", _("{email} is no longer in the team.", email=member.address))
    return to(request, "members.index", team.slug)


async def _find(
    team: Team, user_id: str, rights: Rights, form: AccountForm | None = None
) -> ListedMember | None:
    """Return a member, or None. With a form, it must be who the page showed."""
    async with reading() as session:
        row = await stored_row(session, team, without_nul(user_id))
    if row is None or (form is not None and not form.is_about(row.account)):
        return None
    if (user := await owner_of(row.account)) is None:
        return None
    return _listed(row, user, rights)


def _listed(row: TeamMember, user: Any, rights: Rights) -> ListedMember:  # noqa: ANN401
    role = current_settings().team_roles.get(row.role)
    name = getattr(user, "name", None)
    return ListedMember(
        user=user,
        user_id=row.user_id,
        since=row.account_created_at or "",
        address=name_of(user),
        name=name.strip() if isinstance(name, str) else "",
        role_name=row.role,
        role=label_of(role, row.role),
        joined=format_date(row.joined_at),
        is_self=rights.account == row.account,
        can_change=_can_change(rights, role),
    )


def _invitation(one: Invitation, rights: Rights) -> dict[str, Any]:
    may_give = one.role is not None and _can_change(rights, one.role)
    return {
        "id": one.id,
        "email": one.email,
        "role": role_text(one.role),
        "expires": format_date(one.expires_at),
        "is_expired": one.is_expired,
        "can_resend": may_give,
        "can_cancel": may_give or one.is_expired or one.role is None,
    }


def _can_change(rights: Rights, role: Any) -> bool:  # noqa: ANN401 - a role or None
    """Return whether to show the buttons. The functions behind them check it themselves."""
    mine = rights.role
    return rights.can_manage and mine is not None and (role is None or covers(mine, role))


def _gone(request: Request, team: Team) -> Response:
    tell(request, "error", _("This person isn't in the team any more."))
    return to(request, "members.index", team.slug)


def _keep_owner(request: Request, team: Team, member: ListedMember) -> Response:
    message = _(
        "{email} is the only owner of this team. Make someone else one first.",
        email=member.address,
    )
    tell(request, "error", message)
    return to(request, "members.edit", team.slug, user=member.user_id)
