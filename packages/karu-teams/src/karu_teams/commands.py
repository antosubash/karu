"""Commands for the roles of people, and one that deletes old invitations."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import click
from karu.auth import MustVerifyEmail
from karu.console import ConsoleContext
from karu.dates import now

from karu_teams.access import Grant, grant_role, grants, revoke_lost_role, revoke_role
from karu_teams.accounts import account_of, address_of, user_with_address, user_with_id
from karu_teams.invitations import forget_expired_before
from karu_teams.settings import Settings, current_settings

_PARAMS = (click.Argument(["email"]), click.Argument(["role"]))

__all__ = ["GrantCommand", "PruneInvitationsCommand", "RevokeCommand", "RolesCommand"]


class GrantCommand:
    """Give a user a role in the whole app."""

    name = "teams:grant"
    description = "Give a user a role in the whole app."
    params = _PARAMS

    async def handle(self, c: ConsoleContext) -> int:
        email, role = c.params["email"].strip(), c.params["role"].strip()
        try:
            current_settings().role(role)
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc
        user = await _find_user(c, email)
        if isinstance(user, MustVerifyEmail) and not user.has_verified_email():
            c.warning(f"The account {email} never proved that this address is theirs.")
            if not c.confirm(f"Give its owner the role {role} anyway?", default=False):
                raise click.ClickException("Nobody was given a role.")
        try:
            await grant_role(user, role)
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc
        c.info(f"{email} has the role {role}.")
        return 0


class RevokeCommand:
    """Take a role away from a user, or from a deleted one by the address they had."""

    name = "teams:revoke"
    description = "Take a role away from a user."
    params = _PARAMS

    async def handle(self, c: ConsoleContext) -> int:
        email, role = c.params["email"].strip(), c.params["role"].strip()
        user = await _user(c, email)
        removed = False
        try:
            removed = await revoke_lost_role(email, role)
            if user is not None:
                removed = await revoke_role(user, role) or removed
        except ValueError as exc:
            if not removed:
                raise click.ClickException(str(exc)) from exc
        if user is None and not removed:
            raise _no_user(email)
        if not removed:
            c.error(f"{email} did not have the role {role}.")
            return 1
        c.info(f"{email} no longer has the role {role}.")
        return 0


class RolesCommand:
    """List who has which role."""

    name = "teams:roles"
    description = "List who has which role in the whole app."

    async def handle(self, c: ConsoleContext) -> int:
        settings, found = current_settings(), await grants()
        if not found:
            c.info("Nobody has a role yet. Give someone one with: teams:grant <email> <role>")
            return 0
        people: dict[str, Any] = {}
        for grant in found:
            user_id = grant.account.user_id
            if user_id not in people:
                people[user_id] = await user_with_id(user_id)
        rows = [await _row(settings, grant, people.get(grant.account.user_id)) for grant in found]
        c.table(("Email", "User", "Role", "Since", "Counts"), rows)
        return 0


class PruneInvitationsCommand:
    """Delete invitations to teams that expired long ago."""

    name = "teams:prune-invitations"
    description = "Delete invitations to teams that expired more than 30 days ago."
    params = (
        click.Option(
            ["--days"],
            type=click.IntRange(0, 36_500),
            default=30,
            show_default=True,
            help="Keep those that expired later than this.",
        ),
    )

    async def handle(self, c: ConsoleContext) -> int:
        count = await forget_expired_before(now() - timedelta(days=c.params["days"]))
        c.info(f"Deleted {count} expired invitations.")
        return 0


async def _row(
    settings: Settings,
    grant: Grant,
    user: Any,  # noqa: ANN401 - a user of the app, or None
) -> tuple[str, ...]:
    role, account = settings.roles.get(grant.role), await account_of(user)
    is_theirs = account is not None and account.owns(grant.account)
    if role is None:
        counts = "no, the app has no such role"
    elif account is None:
        counts = "no, there is no such account"
    elif not account.is_dated:
        counts = "no, the account has nothing in created_at"
    elif not is_theirs:
        counts = "no, it was given to an earlier account"
    else:
        counts = "yes"
    name = grant.role if role is None or role.label is None else f"{role.label} ({role.name})"
    since = f"{grant.granted_at:%Y-%m-%d %H:%M}"
    # Otherwise the id can be someone else's now, so show whose role it was.
    email = address_of(user) if is_theirs else grant.email
    return (email or "", grant.account.user_id, name, since, counts)


async def _user(c: ConsoleContext, email: str) -> Any | None:  # noqa: ANN401 - a user of the app
    c.require_service("users", "Options(users=...)")
    return await user_with_address(email)


async def _find_user(c: ConsoleContext, email: str) -> Any:  # noqa: ANN401 - a user of the app
    if (user := await _user(c, email)) is None:
        raise _no_user(email)
    return user


def _no_user(email: str) -> click.ClickException:
    return click.ClickException(f"No user has the address {email}.")
