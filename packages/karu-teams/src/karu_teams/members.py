"""Teams and who is in them. Nothing here asks who is signed in, unless ``by`` says who acts."""

from __future__ import annotations

import secrets
import string
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from karu import broadcast, db, require_app
from karu.db import ForeignKeyViolationError
from karu.strings import slug
from karu.web import ForbiddenError
from sqlalchemy.ext.asyncio import AsyncSession

from karu_teams.accounts import Account, account_of, stored_account_of
from karu_teams.models import Team, TeamMember, reading
from karu_teams.roles import MANAGE_MEMBERS, OWNER, Role, checked_name
from karu_teams.settings import Settings, current_settings

__all__ = [
    "LastOwnerError",
    "Member",
    "Membership",
    "TeamError",
    "TeamInUseError",
    "add_member",
    "assignable_roles",
    "change_role",
    "create_team",
    "delete_team",
    "is_member",
    "leave_team",
    "members_of",
    "remove_member",
    "rename_team",
    "team_role",
    "teams_of",
]

MAX_TEAM_NAME = 100
_NOT_ASKED: Any = object()
"""The default of ``by=``. None can't be it: that is a guest, who may do nothing."""

_SUFFIX = string.ascii_lowercase + string.digits


class TeamError(Exception):
    """Something can't be done with a team as it is now."""


class LastOwnerError(TeamError):
    """A team would have no owner any more."""


class TeamInUseError(TeamError):
    """Rows of the app still belong to a team that should be deleted."""


@dataclass(frozen=True, slots=True)
class Member:
    """A user in a team."""

    user: Any
    role: Role | None
    """None if the app no longer defines the role that is stored. Then the user has no rights."""

    joined_at: datetime


@dataclass(frozen=True, slots=True)
class Membership:
    """A team that a user is in."""

    team: Team
    role: Role | None
    """None if the app no longer defines the role that is stored. Then the user has no rights."""


async def create_team(user: Any, name: str) -> Team:  # noqa: ANN401 - a user of the app
    """Save a new team, and make this user its owner."""
    account = await stored_account_of(user)
    team = Team(name=_checked_team_name(name), slug=_new_slug(name))
    async with db.session() as session:
        session.add(team)
        await session.flush()
        session.add(_new_member(team, account, OWNER))
    return team


async def rename_team(team: Team, name: str) -> bool:
    """Give a team another name, and return False if it had that one already.

    Its address stays the same, so that links keep working.
    """
    checked = _checked_team_name(name)
    async with db.session() as session:
        await _lock(session, team)
        other = sa.and_(Team.id == team.id, Team.name != checked)
        changed: Any = await session.execute(sa.update(Team).where(other).values(name=checked))
    team.name = checked
    return bool(changed.rowcount)


async def delete_team(team: Team) -> None:
    """Delete a team and its members, and close their live connections.

    What your app's foreign keys to it cascade to goes too. Other rows that belong to it raise a
    ``TeamInUseError``, and nothing is deleted.
    """
    try:
        async with db.session() as session:
            await _lock(session, team)
            members = await _living(await _rows(session, team))
            await session.execute(sa.delete(TeamMember).where(TeamMember.team_id == team.id))
            await session.execute(sa.delete(Team).where(Team.id == team.id))
            for _row, user in members:
                await broadcast.disconnect_user(user)  # which waits for the commit
    except ForeignKeyViolationError as exc:
        raise TeamInUseError(f"The team {team.name!r} still has records.") from exc


async def teams_of(user: Any) -> tuple[Membership, ...]:  # noqa: ANN401 - whoever is signed in
    """Return the teams of a user by name."""
    if (account := await account_of(user)) is None:
        return ()
    query = (
        sa.select(Team, TeamMember)
        .join(TeamMember, TeamMember.team_id == Team.id)
        .where(TeamMember.user_id == account.user_id)
        .order_by(Team.name, Team.id)
    )
    async with reading() as session:
        rows = (await session.execute(query)).all()
    roles = current_settings().team_roles
    return tuple(
        Membership(team, roles.get(member.role))
        for team, member in rows
        if account.owns(member.account)
    )


async def members_of(team: Team) -> tuple[Member, ...]:
    """Return the users in a team, those who joined first at the top.

    It leaves out accounts that don't exist any more.
    """
    async with reading() as session:
        rows = await _rows(session, team)
    with db.writer():  # a replica may not know the newest accounts yet
        found = await _living(rows)
    roles = current_settings().team_roles
    return tuple(Member(user, roles.get(row.role), row.joined_at) for row, user in found)


async def is_member(team: Team, user: Any) -> bool:  # noqa: ANN401 - whoever is signed in
    """Return whether a user is in a team, whatever the role."""
    return await _look_up(team, user) is not None


async def team_role(team: Team, user: Any) -> Role | None:  # noqa: ANN401 - whoever is signed in
    """Return the role of a user in a team, or None for someone who has none there.

    It asks the database every time, so that a change counts at once.
    """
    row = await _look_up(team, user)
    return None if row is None else current_settings().team_roles.get(row.role)


async def assignable_roles(team: Team, by: Any) -> tuple[Role, ...]:  # noqa: ANN401 - a user
    """Return the roles that this user may give to others in a team, in the app's order.

    Nobody gives a role with more rights than their own, and only an owner makes someone an owner.
    """
    mine = await team_role(team, by)
    if mine is None or not mine.allows(MANAGE_MEMBERS):
        return ()
    return tuple(role for role in current_settings().team_roles.values() if _covers(mine, role))


async def add_member(
    team: Team,
    user: Any,  # noqa: ANN401 - a user of the app
    role: str,
    *,
    by: Any = _NOT_ASKED,  # noqa: ANN401 - whoever is signed in
) -> bool:
    """Put a user into a team, and return False if they were in it already, with any role.

    With ``by``, check that this user may do that, and raise a ``ForbiddenError`` otherwise.
    """
    wanted = _team_role(current_settings(), role)
    account = await stored_account_of(user)
    async with db.session() as session:
        await _lock(session, team)
        if by is not _NOT_ASKED:
            await _require_right(session, team, by, wanted)
        if (row := await _stored_row(session, team, account.user_id)) is not None:
            if account.owns(row.account):
                return False
            await session.delete(row)  # of an earlier account that had the same id
            await session.flush()
        session.add(_new_member(team, account, wanted))
    return True


async def change_role(
    team: Team,
    user: Any,  # noqa: ANN401 - a user of the app
    role: str,
    *,
    by: Any = _NOT_ASKED,  # noqa: ANN401 - a user of the app
) -> bool:
    """Give a member another role, and return False if they had that one already.

    With ``by``, check that this user may do that, and raise a ``ForbiddenError`` otherwise. The
    last owner can't become something else.
    """
    wanted = _team_role(current_settings(), role)
    async with db.session() as session:
        await _lock(session, team)
        row = await _member_row(session, team, user)
        if by is not _NOT_ASKED:
            await _require_right(session, team, by, row.role, wanted)
        if row.role == OWNER.name and wanted is not OWNER:
            await _require_another_owner(session, team, row)
        if row.role == wanted.name:
            return False
        row.role = wanted.name
    await broadcast.disconnect_user(user)  # an open socket was allowed with the old role
    return True


async def remove_member(team: Team, user: Any, *, by: Any = _NOT_ASKED) -> None:  # noqa: ANN401 - users
    """Take a user out of a team, and close their live connections.

    With ``by``, check that this user may do that, and raise a ``ForbiddenError`` otherwise. The
    last owner can't be removed.
    """
    async with db.session() as session:
        await _lock(session, team)
        row = await _member_row(session, team, user)
        if by is not _NOT_ASKED:
            await _require_right(session, team, by, row.role)
        if row.role == OWNER.name:
            await _require_another_owner(session, team, row)
        await session.delete(row)
    await broadcast.disconnect_user(user)


async def leave_team(team: Team, user: Any) -> None:  # noqa: ANN401 - a user of the app
    """Let a user leave a team. The last owner can't."""
    await remove_member(team, user)


def _new_member(team: Team, account: Account, role: Role) -> TeamMember:
    return TeamMember(
        team_id=team.id,
        user_id=account.user_id,
        account_created_at=account.created_at,
        role=role.name,
    )


async def _lock(session: AsyncSession, team: Team) -> None:
    """Let only one change to the members of a team happen at a time.

    An update holds the row on PostgreSQL, and is what makes SQLite wait before it reads.
    """
    hold = sa.update(Team).where(Team.id == team.id).values(id=Team.id)
    found: Any = await session.execute(hold.execution_options(synchronize_session=False))
    if not found.rowcount:
        raise LookupError(f"The team {team.name!r} doesn't exist any more.")


async def _rows(session: AsyncSession, team: Team) -> Iterable[TeamMember]:
    query = sa.select(TeamMember).where(TeamMember.team_id == team.id).order_by(TeamMember.id)
    return (await session.scalars(query)).all()


async def _living(rows: Iterable[TeamMember]) -> list[tuple[TeamMember, Any]]:
    """Return the rows whose account still exists, with the user."""
    users = require_app("karu_teams").users
    found = []
    for row in rows:
        user = None if users is None else await users.find_by_id(row.user_id)
        account = await account_of(user)
        if account is not None and account.owns(row.account):
            found.append((row, user))
    return found


async def _stored_row(session: AsyncSession, team: Team, user_id: str) -> TeamMember | None:
    query = sa.select(TeamMember).where(
        TeamMember.team_id == team.id, TeamMember.user_id == user_id
    )
    return (await session.scalars(query)).one_or_none()


async def _look_up(team: Team, user: Any) -> TeamMember | None:  # noqa: ANN401
    """Return the row of a user outside of a transaction.

    It asks for the account first: the app's users can need a database connection of their own,
    and holding one while waiting for another can use up the pool.
    """
    if (account := await account_of(user)) is None:
        return None
    async with reading() as session:
        row = await _stored_row(session, team, account.user_id)
    return row if row is not None and account.owns(row.account) else None


async def _row_of(session: AsyncSession, team: Team, user: Any) -> TeamMember | None:  # noqa: ANN401
    if (account := await account_of(user)) is None:
        return None
    row = await _stored_row(session, team, account.user_id)
    return row if row is not None and account.owns(row.account) else None


async def _member_row(session: AsyncSession, team: Team, user: Any) -> TeamMember:  # noqa: ANN401
    if (row := await _row_of(session, team, user)) is None:
        raise LookupError(f"This {type(user).__name__} is not in the team {team.name!r}.")
    return row


async def _require_right(
    session: AsyncSession,
    team: Team,
    by: Any,  # noqa: ANN401 - whoever is signed in
    *concerned: Role | str,
) -> None:
    """Raise unless ``by`` may manage members, and has all the rights of the roles concerned.

    A stored role that the app no longer defines has no rights, so it doesn't count.
    """
    roles = current_settings().team_roles
    actor = await _row_of(session, team, by)
    mine = None if actor is None else roles.get(actor.role)
    if mine is None or not mine.allows(MANAGE_MEMBERS):
        raise ForbiddenError()
    others = [roles.get(role) if isinstance(role, str) else role for role in concerned]
    if not all(_covers(mine, role) for role in others if role is not None):
        raise ForbiddenError()


async def _require_another_owner(session: AsyncSession, team: Team, leaving: TeamMember) -> None:
    owners = [row for row in await _rows(session, team) if row.role == OWNER.name]
    if not await _living(row for row in owners if row is not leaving):
        raise LastOwnerError(f"The team {team.name!r} needs an owner. Make someone else one first.")


def _covers(mine: Role, other: Role) -> bool:
    """Return whether a role has all the rights of another one."""
    if other is OWNER:
        return mine is OWNER
    return all(mine.allows(permission) for permission in other.permissions)


def _team_role(settings: Settings, role: str) -> Role:
    return settings.team_role(checked_name(role, "role"))


def _checked_team_name(name: str) -> str:
    checked = " ".join(name.split())
    if not 0 < len(checked) <= MAX_TEAM_NAME:
        raise ValueError(f"The name of a team has 1 to {MAX_TEAM_NAME} characters.")
    return checked


def _new_slug(name: str) -> str:
    """Return a new address for a team.

    The random part keeps two teams with the same name apart without telling anyone that there
    is another one.
    """
    suffix = "".join(secrets.choice(_SUFFIX) for _ in range(8))
    return f"{slug(name)[:40].strip('-') or 'team'}-{suffix}"
