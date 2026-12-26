"""Teams and who is in them. Nothing here asks who is signed in, unless ``by`` says who acts."""

from __future__ import annotations

import secrets
import string
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from karu import broadcast, db
from karu.db import ForeignKeyViolationError
from karu.strings import slug
from sqlalchemy.ext.asyncio import AsyncSession

from karu_teams.accounts import account_of, stored_account_of
from karu_teams.models import Team, TeamInvitation, TeamMember, reading
from karu_teams.names import checked_team_name
from karu_teams.roles import MANAGE_MEMBERS, OWNER, Role
from karu_teams.rows import (
    covers,
    living,
    lock,
    look_up,
    member_row,
    put_member,
    remove_row,
    require_right,
    rows_of,
    withdraw_invitations,
)
from karu_teams.settings import current_settings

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
    team = Team(name=checked_team_name(name), slug=_new_slug(name))
    async with db.session() as session:
        session.add(team)
        await session.flush()
        await put_member(session, team, account, OWNER)
    return team


async def rename_team(team: Team, name: str, *, by: Any = _NOT_ASKED) -> bool:  # noqa: ANN401 - a user
    """Give a team another name, and return False if it had that one already.

    Its address stays the same, so that links keep working. With ``by``, raise a
    ``ForbiddenError`` unless this user is an owner.
    """
    checked = checked_team_name(name)
    async with db.session() as session:
        await lock(session, team)
        if by is not _NOT_ASKED:
            await require_right(session, team, by, OWNER)
        other = sa.and_(Team.id == team.id, Team.name != checked)
        changed: Any = await session.execute(sa.update(Team).where(other).values(name=checked))
    team.name = checked
    return bool(changed.rowcount)


async def delete_team(team: Team, *, by: Any = _NOT_ASKED) -> None:  # noqa: ANN401 - a user
    """Delete a team, its members and its invitations, and close the live connections.

    What your app's foreign keys to it cascade to goes too. Other rows that belong to it raise a
    ``TeamInUseError``, and nothing is deleted.

    With ``by``, raise a ``ForbiddenError`` unless this user is an owner.
    """
    try:
        async with db.session() as session:
            await lock(session, team)
            if by is not _NOT_ASKED:
                await require_right(session, team, by, OWNER)
            members = await living(await rows_of(session, team))
            for kind in (TeamInvitation, TeamMember):
                await session.execute(sa.delete(kind).where(kind.team_id == team.id))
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
        rows = await rows_of(session, team)
    found = await living(rows)
    roles = current_settings().team_roles
    return tuple(Member(user, roles.get(row.role), row.joined_at) for row, user in found)


async def has_one_owner(team: Team) -> bool:
    """Whether one account that exists owns the team, so that this owner can't be changed."""
    return sum(member.role is OWNER for member in await members_of(team)) == 1


async def is_member(team: Team, user: Any) -> bool:  # noqa: ANN401 - whoever is signed in
    """Return whether a user is in a team, whatever the role."""
    return await look_up(team, user) is not None


async def team_role(team: Team, user: Any) -> Role | None:  # noqa: ANN401 - whoever is signed in
    """Return the role of a user in a team, or None for someone who has none there.

    It asks the database every time, so that a change counts at once.
    """
    row = await look_up(team, user)
    return None if row is None else current_settings().team_roles.get(row.role)


async def assignable_roles(team: Team, by: Any) -> tuple[Role, ...]:  # noqa: ANN401 - a user
    """Return the roles that this user may give to others in a team, in the app's order.

    Nobody gives a role with more rights than their own, and only an owner makes someone an owner.
    """
    mine = await team_role(team, by)
    if mine is None or not mine.allows(MANAGE_MEMBERS):
        return ()
    return tuple(role for role in current_settings().team_roles.values() if covers(mine, role))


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
    wanted = current_settings().team_role(role)
    account = await stored_account_of(user)
    async with db.session() as session:
        await lock(session, team)
        if by is not _NOT_ASKED:
            await require_right(session, team, by, wanted)
        return await put_member(session, team, account, wanted)


async def change_role(
    team: Team,
    user: Any,  # noqa: ANN401 - a user of the app
    role: str,
    *,
    by: Any = _NOT_ASKED,  # noqa: ANN401 - a user of the app
) -> bool:
    """Give a member another role, and return False if they had that one already.

    With ``by``, check that this user may do that, and raise a ``ForbiddenError`` otherwise. The
    last owner can't become something else. The open invitations that the member sent and could not
    send with the new role are deleted.
    """
    wanted = current_settings().team_role(role)
    async with db.session() as session:
        await lock(session, team)
        row = await member_row(session, team, user)
        if by is not _NOT_ASKED:
            await require_right(session, team, by, _role_of(row), wanted)
        if row.role == OWNER.name and wanted is not OWNER:
            await _require_another_owner(session, team, row)
        changed = row.role != wanted.name
        row.role = wanted.name
        await withdraw_invitations(session, team, row.account, wanted)
    # An open socket was allowed with the old role. Also without a change: the call before this
    # one could have failed right here.
    await broadcast.disconnect_user(user)
    return changed


async def remove_member(team: Team, user: Any, *, by: Any = _NOT_ASKED) -> None:  # noqa: ANN401 - users
    """Take a user out of a team, and close their live connections.

    The open invitations that they sent, or that were for them, are deleted.

    With ``by``, check that this user may do that, and raise a ``ForbiddenError`` otherwise. The
    last owner can't be removed.
    """
    async with db.session() as session:
        await lock(session, team)
        row = await member_row(session, team, user)
        if by is not _NOT_ASKED:
            await require_right(session, team, by, _role_of(row))
        if row.role == OWNER.name:
            await _require_another_owner(session, team, row)
        await remove_row(session, team, row, user)
    await broadcast.disconnect_user(user)


async def leave_team(team: Team, user: Any) -> None:  # noqa: ANN401 - a user of the app
    """Let a user leave a team. The last owner can't."""
    await remove_member(team, user)


async def _require_another_owner(session: AsyncSession, team: Team, leaving: TeamMember) -> None:
    owners = [row for row in await rows_of(session, team) if row.role == OWNER.name]
    if not await living(row for row in owners if row is not leaving):
        raise LastOwnerError(f"The team {team.name!r} needs an owner. Make someone else one first.")


def _role_of(row: TeamMember) -> Role | None:
    return current_settings().team_roles.get(row.role)


def _new_slug(name: str) -> str:
    """Return a new address for a team.

    The random part keeps two teams with the same name apart without telling anyone that there
    is another one.
    """
    suffix = "".join(secrets.choice(_SUFFIX) for _ in range(8))
    return f"{slug(name)[:40].strip('-') or 'team'}-{suffix}"
