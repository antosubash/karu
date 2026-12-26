"""Who has which role in the whole app."""

from __future__ import annotations

from typing import Any

from karu import db
from karu.auth import user as signed_in
from karu.i18n import format_date, gettext_noop
from karu.i18n import gettext as _
from karu.pagination import SimplePaginator
from karu.web import NotFoundError, Request, Response
from karu_admin import page, record_change

from karu_teams.access import find_grant, grant_role, grants, revoke_grant, roles_of
from karu_teams.accounts import account_of, address_of
from karu_teams.admin.shared import (
    PER_PAGE,
    ROLES_PAGES,
    AccountForm,
    GiveForm,
    checked_role,
    choices_of,
    find_account,
    label_of,
    page_number,
    refuse_if_gone,
    to,
    without_nul,
)
from karu_teams.holders import Holder, Standing, holders
from karu_teams.settings import current_settings


class RevokeForm(AccountForm):
    role: str


async def index(request: Request) -> Response:
    """List the roles that were given, the oldest first, also those that no longer count."""
    number = page_number(request)
    found = await grants(limit=PER_PAGE + 1, offset=(number - 1) * PER_PAGE)
    rows = [_row(holder) for holder in await holders(found[:PER_PAGE])]
    return await page(
        "teams::admin/roles/index",
        {
            "rows": rows,
            "pages": SimplePaginator(rows, PER_PAGE, number, len(found) > PER_PAGE),
            "has_roles": bool(current_settings().roles),
        },
    )


async def create(request: Request) -> Response:
    """Ask who should get which role."""
    roles = choices_of(current_settings().roles.values())
    return await page("teams::admin/roles/create", {"roles": roles})


async def store(request: Request) -> Response:
    """Give a role to an account."""
    form = await request.validate(GiveForm)
    role = checked_role(form, form.role, current_settings().roles)
    user = await find_account(form)
    email = address_of(user) or form.email
    with refuse_if_gone(form):
        given = await _give(user, email, role)
    label = label_of(current_settings().role(role), role)
    if given:
        message = _("{email} has the role {role} now.", email=email, role=label)
        request.session.flash("admin_status", message)
    else:
        message = _(
            "{email} had the role {role} already. Nothing changed.", email=email, role=label
        )
        request.session.flash("admin_problem", message)
    return to(request, "teams-roles.index")


async def show(request: Request) -> Response:
    """Show the role ``?role=`` of the user ``?user=``, and ask before it is taken away."""
    query = request.query_params
    holder = await _find(query.get("user", ""), query.get("role", ""))
    return await page(
        "teams::admin/roles/show", {"held": _row(holder), "is_own": await _is_own(holder)}
    )


async def destroy(request: Request) -> Response:
    """Take a role away. The account stays."""
    form = await request.validate(RevokeForm)
    holder = await _find(form.user, form.role)
    if not form.is_about(holder.grant.account):
        raise NotFoundError()
    is_own, name = await _is_own(holder), _name(holder)
    async with db.session():
        if not await revoke_grant(holder.grant):
            raise NotFoundError()
        await _remember(gettext_noop("Took a role away"), name, holder.grant.role)
    label = label_of(holder.role, holder.grant.role)
    message = _("{email} no longer has the role {role}.", email=name, role=label)
    request.session.flash("admin_status", message)
    # Without their own role they may not see these pages any more, but perhaps the first one.
    return to(request, "dashboard" if is_own else "teams-roles.index")


async def _give(user: Any, email: str, role: str) -> bool:  # noqa: ANN401 - a user of the app
    async with db.session():
        if role in {one.name for one in await roles_of(user)}:
            return False
        await grant_role(user, role)
        await _remember(gettext_noop("Gave someone a role"), email, role)
    return True


async def _find(user_id: str, role: str) -> Holder:
    grant = await find_grant(without_nul(user_id), without_nul(role))
    if grant is None:
        raise NotFoundError()
    return (await holders([grant]))[0]


async def _is_own(holder: Holder) -> bool:
    """Return whether whoever is signed in would lose rights without this role."""
    account = await account_of(signed_in())
    owns = account is not None and account.owns(holder.grant.account)
    return owns and holder.standing is Standing.COUNTS


def _name(holder: Holder) -> str:
    return holder.email or f"#{holder.grant.account.user_id}"


def _row(holder: Holder) -> dict[str, str]:
    return {
        "user": holder.grant.account.user_id,
        "account_since": holder.grant.account.created_at or "",
        "name": _name(holder),
        "role": holder.grant.role,
        "label": label_of(holder.role, holder.grant.role),
        "since": format_date(holder.grant.granted_at),
        "standing": _(holder.standing.value),
        "counts": "yes" if holder.standing is Standing.COUNTS else "",
    }


async def _remember(action: str, email: str, role: str) -> None:
    """Which role it is says what was done, and is no value of a field that could be private."""
    await record_change(ROLES_PAGES, action, f"{email}: {role}")
