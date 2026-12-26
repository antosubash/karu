"""The members of a team: add one, give one another role, and take one out."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from karu import db
from karu.i18n import format_date, gettext_noop
from karu.i18n import gettext as _
from karu.web import NotFoundError, Request, Response
from karu_admin import page, record_change

from karu_teams.accounts import account_of, address_of, owner_of, user_with_id
from karu_teams.admin.shared import (
    TEAMS_PAGES,
    AccountForm,
    GiveForm,
    answer_404_if_gone,
    checked_role,
    find_account,
    label_of,
    refuse_if_gone,
    team_of,
    team_role_choices,
    to,
    without_nul,
)
from karu_teams.members import (
    LastOwnerError,
    add_member,
    change_role,
    members_of,
    remove_member,
)
from karu_teams.models import Team, TeamMember, reading
from karu_teams.roles import OWNER
from karu_teams.rows import lock, remove_row, stored_row
from karu_teams.settings import current_settings


class RoleForm(AccountForm):
    role: str = ""


@dataclass(frozen=True, slots=True)
class ListedMember:
    """Someone in a team as the pages show them."""

    row: TeamMember
    user: Any
    """None if the account doesn't count. The team still has its row until someone removes it."""

    is_gone: bool
    """Whether that is because the account is gone, and not because its ``created_at`` is empty."""

    name: str
    known_as: str
    """The name in the history, which is the same in every language."""

    role: str
    joined: str


async def listed_member(row: TeamMember) -> ListedMember:
    user = await owner_of(row.account)
    now = None if user is not None else await account_of(await user_with_id(row.user_id))
    is_gone = user is None and (now is None or now.is_dated)
    known_as = (user and address_of(user)) or f"#{row.user_id}"
    if is_gone:
        name = _("Deleted account {id}", id=known_as)
    elif user is None:
        name = _("Account {id}", id=known_as)
    else:
        name = known_as
    role = label_of(current_settings().team_roles.get(row.role), row.role)
    return ListedMember(row, user, is_gone, name, known_as, role, format_date(row.joined_at))


async def create(request: Request) -> Response:
    """Ask for the address of a new member."""
    team = await team_of(request)
    roles = team_role_choices(current_settings().team_roles.values())
    return await page("teams::admin/members/create", {"team": team, "roles": roles})


async def store(request: Request) -> Response:
    """Put a user into the team."""
    team = await team_of(request)
    form = await request.validate(GiveForm)
    role = checked_role(form, form.role, current_settings().team_roles)
    user = await find_account(form)
    name = address_of(user) or form.email
    with answer_404_if_gone(), refuse_if_gone(form):
        async with db.session():
            if added := await add_member(team, user, role):
                await _remember(gettext_noop("Added a member"), team, name)
    if added:
        request.session.flash("admin_status", _("{email} is in the team now.", email=name))
    else:
        request.session.flash(
            "admin_problem", _("{email} was in the team already. Nothing changed.", email=name)
        )
    return to(request, "teams.show", team.slug)


async def edit(request: Request) -> Response:
    """Show what can be done with the member with the id ``?user=``."""
    team = await team_of(request)
    member = await _find_member(team, request.query_params.get("user", ""))
    roles = team_role_choices(current_settings().team_roles.values())
    data = {"team": team, "member": member, "roles": roles}
    data["only_owner"] = await _is_only_owner(team, member)
    return await page("teams::admin/members/edit", data)


async def update(request: Request) -> Response:
    """Give a member another role."""
    team = await team_of(request)
    form = await request.validate(RoleForm)
    member = await _find_member(team, form.user, form)
    role = checked_role(form, form.role, current_settings().team_roles)
    if member.user is None:
        raise NotFoundError()
    try:
        with answer_404_if_gone():
            async with db.session():
                if await change_role(team, member.user, role):
                    changed = (gettext_noop("Role"),)
                    await _remember(
                        gettext_noop("Changed a member"), team, member.known_as, changed
                    )
    except LastOwnerError:
        return _keep_owner(request, team, member)
    request.session.flash("admin_status", _("The role of {email} was saved.", email=member.name))
    return to(request, "teams.show", team.slug)


async def destroy(request: Request) -> Response:
    """Take a member out of the team. The account stays."""
    team = await team_of(request)
    form = await request.validate(AccountForm)
    member = await _find_member(team, form.user, form)
    try:
        with answer_404_if_gone():
            async with db.session():
                if member.user is None:
                    await _remove_row(team, member)
                else:
                    await remove_member(team, member.user)
                await _remember(gettext_noop("Removed a member"), team, member.known_as)
    except LastOwnerError:
        return _keep_owner(request, team, member)
    request.session.flash("admin_status", _("{email} is no longer in the team.", email=member.name))
    return to(request, "teams.show", team.slug)


async def _find_member(team: Team, user_id: str, form: AccountForm | None = None) -> ListedMember:
    """Return a member, or answer with a 404. With a form, it must be who the page showed."""
    async with reading() as session:
        row = await stored_row(session, team, without_nul(user_id))
    if row is None or (form is not None and not form.is_about(row.account)):
        raise NotFoundError()
    return await listed_member(row)


async def _is_only_owner(team: Team, member: ListedMember) -> bool:
    """Whether this is the one owner that counts, who can't be changed or removed."""
    if member.user is None or member.row.role != OWNER.name:
        return False
    return sum(one.role is OWNER for one in await members_of(team)) == 1


async def _remove_row(team: Team, member: ListedMember) -> None:
    """Remove a member whose account doesn't count. Such an owner doesn't either, so any can go."""
    row = member.row
    # Whoever has the id of a deleted account by now is someone else.
    user = None if member.is_gone else await user_with_id(row.user_id)
    async with db.session() as session:
        await lock(session, team)
        now = await stored_row(session, team, row.user_id)
        if now is None or now.account != row.account:
            raise LookupError("Someone else removed this member just now.")
        await remove_row(session, team, now, user)


async def _remember(action: str, team: Team, name: str, fields: tuple[str, ...] = ()) -> None:
    await record_change(TEAMS_PAGES, action, f"{team.name}: {name}", fields=fields)


def _keep_owner(request: Request, team: Team, member: ListedMember) -> Response:
    request.session.flash(
        "admin_problem",
        _(
            "{email} is the only owner of this team. Make someone else one first.",
            email=member.name,
        ),
    )
    return to(request, "teams.members.edit", team.slug, user=member.row.user_id)
