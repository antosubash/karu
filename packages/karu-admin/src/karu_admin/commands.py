"""Commands that let people into the panel and shut them out."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import click
from karu import services_of
from karu.auth import Authenticatable, ModelUsers, MustVerifyEmail, Users, check_ability
from karu.console import ConsoleContext
from karu.dates import now
from karu.db import UniqueViolationError
from karu.mail import Address

from karu_admin.access import is_member, members, remove_member
from karu_admin.attention import find_problems
from karu_admin.display import text_of
from karu_admin.history import forget_before, remember
from karu_admin.models import AdminMember
from karu_admin.notices import mail_new
from karu_admin.settings import Settings
from karu_admin.setup import (
    PASSWORD_RULE,
    SETUP_LINK_LIFETIME,
    AccountCreationError,
    UnsupportedUserModelError,
    create_user_account,
    field_label,
    grant_member_and_close_setup,
    is_valid_email,
    required_user_fields,
    setup_state,
    setup_url,
)


class SetupCommand:
    """Print a short-lived signed link to create the panel's first admin in the browser."""

    name = "admin:setup"
    description = "Print a one-time link to set up the first admin in the browser."

    async def handle(self, c: ConsoleContext) -> int:
        app = c.require_app()
        if not services_of(Settings).uses_default_access:
            c.error("This app decides admin access with its own can_enter rule, so setup is off.")
            return 1
        state, ready = await setup_state(app)
        if state == "closed":
            c.error("Setup is already complete. Let more people in with: admin:grant <email>")
            return 1
        if not ready.has_key:
            c.error("Set APP_KEY before running admin:setup.")
            return 1
        if not ready.has_tables:
            c.error("The database tables are not ready yet. Run migrate first.")
            return 1
        minutes = int(SETUP_LINK_LIFETIME.total_seconds() // 60)
        url = setup_url(app)
        c.info(f"Open this link within {minutes} minutes to create the first admin and sign in:")
        c.info(f"  {url}")
        c.info("The link works once: setup closes as soon as the panel has an admin.")
        return 0


class GrantCommand:
    """Let a user into the panel, and create the account if there is none."""

    name = "admin:grant"
    description = "Let a user into the admin panel, creating the account if needed."
    params = (click.Argument(["email"]),)

    async def handle(self, c: ConsoleContext) -> int:
        users, email = c.require_app().users, c.params["email"].strip()
        found = await users.find_by_email(email)
        if found is None:
            found = await _create_user(c, users, email)
        elif isinstance(found, MustVerifyEmail) and not found.has_verified_email():
            c.warning(f"The account {email} never proved that this address is theirs.")
            if not c.confirm("Let its owner in anyway?", default=False):
                raise click.ClickException("Nobody was let in.")
        await grant_member_and_close_setup(users, found, email)
        await remember("member.grant", email)
        if not await _can_enter(found):
            c.error(f"{email} is a member now, but the app's own can_enter still refuses them.")
            return 1
        c.info(f"{email} can use the admin panel.")
        return 0


class RevokeCommand:
    """Shut a user out of the panel. The account itself stays."""

    name = "admin:revoke"
    description = "Shut a user out of the admin panel."
    params = (click.Argument(["email"]),)

    async def handle(self, c: ConsoleContext) -> int:
        users, email = c.require_app().users, c.params["email"].strip()
        found = await users.find_by_email(email)
        removed = await remove_member(None if found is None else found.auth_id(), email)
        if removed:
            await remember("member.revoke", email)
        # Someone who changed their address since is found by id only.
        people = [found, *[await users.find_by_id(user_id) for user_id in removed]]
        if any([person is not None and await _can_enter(person) for person in people]):
            c.error(f"The app's own can_enter still lets {email} in.")
            return 1
        if not removed:
            c.error(f"{email} was not let into the admin panel.")
            return 1
        c.info(f"{email} can no longer use the admin panel.")
        return 0


class MembersCommand:
    """List who was let into the panel."""

    name = "admin:members"
    description = "List the users who can use the admin panel."

    async def handle(self, c: ConsoleContext) -> int:
        found = await members()
        if not found:
            c.info("Nobody yet. Let someone in with: admin:grant <email>")
            return 0
        rows = [(m.email, m.user_id, text_of(m.created_at), await _is_current(c, m)) for m in found]
        c.table(("Email", "User", "Since", "Can enter"), rows)
        return 0


class CheckCommand:
    """Say what needs attention, as the first page of the panel does."""

    name = "admin:check"
    description = "List what needs attention, or mail what is new. Exits 1 if it only lists."
    params = (
        click.Option(
            ["--mail"],
            multiple=True,
            metavar="ADDRESS",
            help="Mail it here instead: each problem at once, and then once a day.",
        ),
    )

    async def handle(self, c: ConsoleContext) -> int:
        try:
            receivers = [Address(email) for email in c.params["mail"]]
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc
        problems = await find_problems()
        if receivers:
            sent = await mail_new(problems, receivers)
            c.info(f"Mailed {sent} of {len(problems)} problems.")
            return 0
        for problem in problems:
            c.error(problem.text)
        if not problems:
            c.info("Nothing needs attention.")
        return 1 if problems else 0


class PruneHistoryCommand:
    """Delete old entries of the panel's history."""

    name = "admin:prune-history"
    description = "Delete what the admin panel's history has from more than a year ago."
    params = (
        click.Option(
            ["--days"],
            type=click.IntRange(0, 36_500),
            default=365,
            show_default=True,
            help="Keep what is newer than this.",
        ),
    )

    async def handle(self, c: ConsoleContext) -> int:
        count = await forget_before(now() - timedelta(days=c.params["days"]))
        c.info(f"Deleted {count} old entries of the history.")
        return 0


async def _is_current(c: ConsoleContext, member: AdminMember) -> str:
    """Return whether the account is still the one that was let in."""
    user = await c.require_app().users.find_by_id(member.user_id)
    return "yes" if user is not None and await is_member(user) else "no, grant again"


async def _can_enter(user: Authenticatable) -> bool:
    return (await check_ability(services_of(Settings).can_enter, user=user)).allowed


async def _create_user(c: ConsoleContext, users: Users[Any], email: str) -> Authenticatable:
    if not isinstance(users, ModelUsers):
        raise click.ClickException(f"No user has the address {email}. Create the account first.")
    if not is_valid_email(email):
        raise click.ClickException(f"{email!r} is not an email address.")
    try:
        fields = required_user_fields(users)
    except UnsupportedUserModelError as exc:
        raise click.ClickException(str(exc)) from exc
    if not c.confirm(f"No user has the address {email}. Create the account?", default=False):
        raise click.ClickException("Nobody was let in.")
    values: dict[str, Any] = {name: _answer(c, field_label(name)) for name in fields.texts}
    values |= {name: c.confirm(f"{field_label(name)}?", default=False) for name in fields.flags}
    password = c.secret("Password")
    if problems := PASSWORD_RULE.validate(password):
        raise click.ClickException(" ".join(problems))
    if c.secret("Password again") != password:
        raise click.ClickException("The passwords are not the same.")
    try:
        password_hash = await c.require_app().hasher.make(password)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    try:
        return await create_user_account(users, email, password_hash, values)
    except UniqueViolationError as exc:
        raise click.ClickException("Another account already has one of these values.") from exc
    except AccountCreationError as exc:
        raise click.ClickException(str(exc)) from exc


def _answer(c: ConsoleContext, question: str) -> str:
    answer = c.ask(question)
    if not answer:
        raise click.ClickException(f"{question} is required.")
    return answer
