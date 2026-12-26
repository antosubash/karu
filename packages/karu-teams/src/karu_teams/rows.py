"""The stored rows of a team, and what one member may do to another. Internal to the package.

Whoever changes the members or invitations of a team calls ``lock()`` first in the transaction.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import sqlalchemy as sa
from karu.web import ForbiddenError
from sqlalchemy.ext.asyncio import AsyncSession

from karu_teams.accounts import Account, account_of, address_key, address_of, user_with_id
from karu_teams.models import Team, TeamInvitation, TeamMember, reading
from karu_teams.roles import MANAGE_MEMBERS, OWNER, Role
from karu_teams.settings import current_settings

__all__ = [
    "allowed",
    "covers",
    "living",
    "living_user",
    "lock",
    "look_up",
    "member_row",
    "put_member",
    "remove_row",
    "require_right",
    "row_of",
    "rows_of",
    "withdraw_invitations",
]


async def lock(session: AsyncSession, team: Team) -> None:
    """Let only one change to the members and invitations of a team happen at a time.

    An update holds the row on PostgreSQL, and is what makes SQLite wait before it reads.
    """
    hold = sa.update(Team).where(Team.id == team.id).values(id=Team.id)
    found: Any = await session.execute(hold.execution_options(synchronize_session=False))
    if not found.rowcount:
        raise LookupError(f"The team {team.name!r} doesn't exist any more.")


async def rows_of(session: AsyncSession, team: Team) -> Iterable[TeamMember]:
    """Return the stored members of a team, those who joined first at the top."""
    query = sa.select(TeamMember).where(TeamMember.team_id == team.id).order_by(TeamMember.id)
    return (await session.scalars(query)).all()


async def living(rows: Iterable[TeamMember]) -> list[tuple[TeamMember, Any]]:
    """Return the rows whose account still exists, with the user."""
    found = [(row, await living_user(row.account)) for row in rows]
    return [(row, user) for row, user in found if user is not None]


async def living_user(stored: Account) -> Any:  # noqa: ANN401 - a user of the app
    """Return the user of a stored account, or None if that account doesn't exist any more."""
    user = await user_with_id(stored.user_id)
    account = await account_of(user)
    return user if account is not None and account.owns(stored) else None


async def look_up(team: Team, user: Any) -> TeamMember | None:  # noqa: ANN401
    """Return the row of a user outside of a transaction, or None if they aren't in the team.

    It asks for the account first: the app's users can need a database connection of their own,
    and holding one while waiting for another can use up the pool.
    """
    if (account := await account_of(user)) is None:
        return None
    async with reading() as session:
        row = await _stored_row(session, team, account.user_id)
    return row if row is not None and account.owns(row.account) else None


async def row_of(session: AsyncSession, team: Team, user: Any) -> TeamMember | None:  # noqa: ANN401
    """Return the row of a user in a team, or None if they aren't in it."""
    if (account := await account_of(user)) is None:
        return None
    row = await _stored_row(session, team, account.user_id)
    return row if row is not None and account.owns(row.account) else None


async def member_row(session: AsyncSession, team: Team, user: Any) -> TeamMember:  # noqa: ANN401
    """Return the row of a user in a team, or raise if they aren't in it."""
    if (row := await row_of(session, team, user)) is None:
        raise LookupError(f"This {type(user).__name__} is not in the team {team.name!r}.")
    return row


async def put_member(session: AsyncSession, team: Team, account: Account, role: Role) -> bool:
    """Put an account into a team, and return False if it was in it already, with any role."""
    if (row := await _stored_row(session, team, account.user_id)) is not None:
        if account.owns(row.account):
            return False
        await session.delete(row)  # of an earlier account that had the same id
        await session.flush()
    session.add(
        TeamMember(
            team_id=team.id,
            user_id=account.user_id,
            account_created_at=account.created_at,
            role=role.name,
        )
    )
    return True


async def remove_row(session: AsyncSession, team: Team, row: TeamMember, user: Any) -> None:  # noqa: ANN401
    """Take a member out, with the open invitations that they sent, and any to their own address.

    Someone who got one and was then added in another way could otherwise come back with it.
    """
    await session.delete(row)
    await withdraw_invitations(session, team, row.account, None)
    # As it is stored now, because the user can have been loaded before their address changed.
    stored = await living_user(row.account)
    if (address := address_of(user if stored is None else stored)) is not None:
        theirs = sa.delete(TeamInvitation).where(
            TeamInvitation.team_id == team.id, TeamInvitation.email == address_key(address)
        )
        await session.execute(theirs)


async def require_right(
    session: AsyncSession,
    team: Team,
    by: Any,  # noqa: ANN401 - whoever is signed in
    *roles: Role | None,
) -> Account:
    """Raise unless ``by`` is allowed to do what concerns these roles. Return the account."""
    return allowed(await row_of(session, team, by), *roles)


def allowed(actor: TeamMember | None, *roles: Role | None) -> Account:
    """Raise unless a member may manage others, and has all the rights of each of these roles.

    None is a role that the app no longer defines, which has no rights. Return the account.
    """
    mine = None if actor is None else current_settings().team_roles.get(actor.role)
    if actor is None or mine is None or not mine.allows(MANAGE_MEMBERS):
        raise ForbiddenError()
    if not all(covers(mine, role) for role in roles if role is not None):
        raise ForbiddenError()
    return actor.account


async def withdraw_invitations(
    session: AsyncSession, team: Team, account: Account, role: Role | None
) -> None:
    """Delete the invitations that an account sent and couldn't send with this role.

    None is for someone who isn't in the team any more.
    """
    query = sa.select(TeamInvitation).where(
        TeamInvitation.team_id == team.id, TeamInvitation.invited_by == account.user_id
    )
    roles = current_settings().team_roles
    for row in (await session.scalars(query)).all():
        if row.inviter == account and not _may_give(role, roles.get(row.role)):
            await session.delete(row)


def covers(mine: Role, other: Role) -> bool:
    """Return whether a role has all the rights of another one."""
    if other is OWNER:
        return mine is OWNER
    return all(mine.allows(permission) for permission in other.permissions)


def _may_give(mine: Role | None, wanted: Role | None) -> bool:
    if mine is None or wanted is None:
        return False
    return mine.allows(MANAGE_MEMBERS) and covers(mine, wanted)


async def _stored_row(session: AsyncSession, team: Team, user_id: str) -> TeamMember | None:
    query = sa.select(TeamMember).where(
        TeamMember.team_id == team.id, TeamMember.user_id == user_id
    )
    return (await session.scalars(query)).one_or_none()
