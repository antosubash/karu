"""What a role lets someone do, and who has which role in the whole app."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from karu import db, require_app
from karu.auth import Ability
from karu.dates import now, parse

from karu_teams.accounts import Account, account_of, address_of, stored_account_of
from karu_teams.current import current_team
from karu_teams.members import team_role
from karu_teams.roles import Role, checked_name
from karu_teams.settings import current_settings

_TABLE = "teams_roles"

__all__ = [
    "Grant",
    "can",
    "grant_role",
    "grants",
    "revoke_lost_role",
    "revoke_role",
    "roles_of",
    "team_can",
]


@dataclass(frozen=True, slots=True)
class Grant:
    """A stored role of a user, whether or not it still counts."""

    account: Account
    role: str
    email: str | None
    """The address when the role was given, for people to read. It gives no rights."""

    granted_at: datetime


def can(permission: str) -> Ability[Any]:
    """Return an ``Ability`` for users with a role that has this permission.

    Use it in ``authorize(can("orders:refund"))``, or wherever a package asks who may do something.
    It can be made at import time: it asks for the roles of the app that is running when it is
    checked. For someone who is signed in, it raises an error then if no role of that app names the
    permission. A guest gets a plain no, also for a misspelled permission.
    """
    wanted = checked_name(permission, "permission")

    async def allowed(user: Any, *_: Any) -> bool:  # noqa: ANN401 - the app's user and record
        current_settings().require_permission(wanted)
        return any(role.allows(wanted) for role in await roles_of(user))

    return Ability(allowed, name=f"can({wanted!r})")


def team_can(permission: str) -> Ability[Any]:
    """Return an ``Ability`` for members whose role in the current team has this permission.

    It never looks at app-wide roles, and ``can()`` never at those in a team: anyone can make a team
    and own it. For someone who is signed in, it raises an error if no role inside a team names the
    permission, and if there is no current team.
    """
    wanted = checked_name(permission, "permission")

    async def allowed(user: Any, *_: Any) -> bool:  # noqa: ANN401 - the app's user and record
        current_settings().require_team_permission(wanted)
        role = await team_role(current_team(), user)
        return role is not None and role.allows(wanted)

    return Ability(allowed, name=f"team_can({wanted!r})")


async def roles_of(user: Any) -> tuple[Role, ...]:  # noqa: ANN401 - whoever is signed in
    """Return the roles that a user has now, in the order in which the app defines them.

    It asks the database every time. A remembered answer would outlive a grant that is rolled back,
    and a revoke while a WebSocket stays open.

    It doesn't ask whether the account still exists: a deleted user that your code keeps in memory
    has its roles until they are taken away.
    """
    settings = current_settings()
    if not settings.roles or (account := await account_of(user)) is None:
        return ()
    query = db.table(_TABLE).use_writer()  # not from a replica, so that a revoke counts at once
    rows = await query.where("user_id", account.user_id).get()
    names = {
        row["role"]
        for row in rows
        if account.owns(Account(row["user_id"], row["account_created_at"]))
    }
    return tuple(role for name, role in settings.roles.items() if name in names)


async def grant_role(user: Any, role: str) -> None:  # noqa: ANN401 - a user of the app
    """Give a user a role. Doing it again saves only the time and the address of now."""
    name = current_settings().role(checked_name(role, "role")).name
    account = await stored_account_of(user)
    row = {
        "user_id": account.user_id,
        "role": name,
        "email": address_of(user),
        "account_created_at": account.created_at,
        "granted_at": now(),
    }
    # One statement, so that two grants at the same moment can't collide.
    await db.table(_TABLE).upsert(
        [row],
        ("user_id", "role"),
        ("email", "account_created_at", "granted_at"),
        idempotent=True,
    )


async def revoke_role(user: Any, role: str) -> bool:  # noqa: ANN401 - a user of the app
    """Take a role away from a user, and return whether there was one to take.

    A role that the app no longer defines can still be taken away from those who have it stored.
    """
    name, account = checked_name(role, "role"), await account_of(user)
    if account is not None:
        # Whenever the account was made: a role of an earlier account with this id can go too.
        stored = db.table(_TABLE).where("user_id", account.user_id).where("role", name)
        if await stored.delete():
            return True
    current_settings().role(name)
    return False


async def revoke_lost_role(email: str, role: str) -> bool:
    """Take a role away that was given to this address and counts for no account any more.

    It leaves out an account that still has the role and only changed its address: someone else can
    have the old one now. Return whether there was a role to take.
    """
    name, users, removed = checked_name(role, "role"), require_app("karu_teams").users, False
    for grant in await grants():
        if grant.role != name or grant.email is None or grant.email.lower() != email.lower():
            continue
        user = None if users is None else await users.find_by_id(grant.account.user_id)
        account = await account_of(user)
        if account is None or not account.owns(grant.account):
            # With the address, a new account that gets the role right now keeps it.
            stored = db.table(_TABLE).where("user_id", grant.account.user_id).where("role", name)
            removed = bool(await stored.where("email", grant.email).delete()) or removed
    return removed


async def grants() -> list[Grant]:
    """Return every stored role of every user, oldest first."""
    rows = await db.table(_TABLE).use_writer().order_by("id").get()
    return [
        Grant(
            Account(row["user_id"], row["account_created_at"]),
            row["role"],
            row["email"],
            parse(row["granted_at"]),
        )
        for row in rows
    ]
