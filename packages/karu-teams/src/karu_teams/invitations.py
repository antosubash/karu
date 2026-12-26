"""Invitations to a team, by mail. Only the hash of what is in the link is stored."""

from __future__ import annotations

import hashlib
import math
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import sqlalchemy as sa
from karu import db, require_app
from karu.dates import now
from karu.i18n import gettext as _
from karu.mail import Address
from karu.web import ForbiddenError, TooManyAttemptsError
from sqlalchemy.ext.asyncio import AsyncSession

from karu_teams.accounts import (
    Account,
    address_key,
    address_of,
    is_unproven,
    owner_of,
    stored_user_of,
    user_with_address,
)
from karu_teams.invitation_mail import LIFETIME_DAYS, send_invitation
from karu_teams.members import TeamError
from karu_teams.models import Team, TeamInvitation, reading
from karu_teams.roles import Role
from karu_teams.rows import allowed, lock, look_up, put_member, require_right, row_of
from karu_teams.settings import current_settings

__all__ = [
    "AlreadyMemberError",
    "Invitation",
    "InvitationError",
    "accept_invitation",
    "cancel_invitation",
    "decline_invitation",
    "find_invitation",
    "forget_expired_before",
    "invitations_of",
    "invite",
    "resend_invitation",
]

MAX_ADDRESS = 254
MAILS_PER_PERSON = 20
MAILS_PER_TEAM = 50
_HOUR = 3_600.0


class InvitationError(TeamError):
    """An invitation can't be used: it is unknown, answered, cancelled or expired."""


class AlreadyMemberError(TeamError):
    """The invited address is that of someone in the team."""


@dataclass(frozen=True, slots=True)
class Invitation:
    """An invitation that nobody has answered yet."""

    id: str
    team: Team
    email: str
    role: Role | None
    """None if the app no longer defines the role that is stored. Then nobody can accept it."""

    expires_at: datetime
    inviter: Any
    """The user who sent it last, or None if that account doesn't exist any more."""

    @property
    def is_expired(self) -> bool:
        """Whether it is too late to accept it."""
        return now() >= self.expires_at


async def invite(team: Team, email: str, role: str, *, by: Any) -> Invitation:  # noqa: ANN401
    """Mail someone a link to join a team, which works for 7 days.

    It replaces an earlier invitation of this address to the team. ``by`` must be a member who may
    give this role, or it raises a ``ForbiddenError``. It never tells whether the address has an
    account, unless that account is in the team: then it raises an ``AlreadyMemberError``.
    """
    wanted, address = current_settings().team_role(role), _checked_address(email)
    await _count_mail(team, by, wanted)
    token = secrets.token_urlsafe(32)
    async with db.session() as session:
        await lock(session, team)
        same = sa.select(TeamInvitation).where(
            TeamInvitation.team_id == team.id, TeamInvitation.email == address
        )
        earlier = (await session.scalars(same)).one_or_none()
        inviter = await require_right(session, team, by, wanted, _guarded_role(earlier))
        await _refuse_member(session, team, Address(email).email)
        if earlier is not None:
            await session.delete(earlier)
            await session.flush()
        row = TeamInvitation(
            team_id=team.id,
            email=address,
            role=wanted.name,
            token_hash=_hash(token),
            invited_by=inviter.user_id,
            inviter_created_at=inviter.created_at,
            expires_at=_new_end(),
        )
        session.add(row)
    send_invitation(team.name, address, token)
    return await _shown(team, row)


async def resend_invitation(team: Team, invitation_id: str, *, by: Any) -> None:  # noqa: ANN401
    """Mail a new link, which works for 7 days. The old one stops working.

    From then on, ``by`` is who sent the invitation.
    """
    async with reading() as session:
        role = _role_of(await _row(session, team, invitation_id))
    await _count_mail(team, by, role)
    token = secrets.token_urlsafe(32)
    async with db.session() as session:
        await lock(session, team)
        row = await _row(session, team, invitation_id)
        role, address = _role_of(row), row.email
        inviter = await require_right(session, team, by, role)
        if role is None:
            raise InvitationError(f"The app has no role {row.role!r} inside a team any more.")
        await _refuse_member(session, team, address)
        row.token_hash, row.expires_at = _hash(token), _new_end()
        row.invited_by, row.inviter_created_at = inviter.user_id, inviter.created_at
    send_invitation(team.name, address, token)


async def cancel_invitation(team: Team, invitation_id: str, *, by: Any) -> None:  # noqa: ANN401
    """Delete an invitation, so that its link stops working."""
    async with db.session() as session:
        await lock(session, team)
        row = await _row(session, team, invitation_id)
        await require_right(session, team, by, _guarded_role(row))
        await session.delete(row)


async def invitations_of(team: Team) -> tuple[Invitation, ...]:
    """Return the invitations of a team that nobody answered, also expired ones, oldest first."""
    query = (
        sa.select(TeamInvitation)
        .where(TeamInvitation.team_id == team.id)
        .order_by(TeamInvitation.created_at, TeamInvitation.id)
    )
    async with reading() as session:
        rows = (await session.scalars(query)).all()
    inviters: dict[Account, Any] = {}
    for row in rows:
        if row.inviter not in inviters:
            inviters[row.inviter] = await owner_of(row.inviter)
    return tuple(_invitation(team, row, inviters[row.inviter]) for row in rows)


async def find_invitation(token: str) -> Invitation | None:
    """Return the invitation of a link, or None if it can't be used (any more).

    It doesn't ask who is signed in. Whoever has the link sees whom it is for.
    """
    found = await _find(token)
    return None if found is None else await _shown(*found)


async def accept_invitation(token: str, user: Any) -> Team:  # noqa: ANN401 - a user of the app
    """Put a user into the team of an invitation, and return the team. The link works once.

    Only an account with the invited address may do that, and it must have verified that address if
    the user model is a ``MustVerifyEmail``. Otherwise it raises a ``ForbiddenError``. Someone who
    is in the team already keeps their role.
    """
    account, stored = await stored_user_of(user)
    team = await _team_of(token)
    async with db.session() as session:
        row = await _open_row(session, team, token, stored)
        if is_unproven(stored):
            raise ForbiddenError(_("Verify your email address first."))
        await put_member(session, team, account, current_settings().team_role(row.role))
        await session.delete(row)
    return team


async def decline_invitation(token: str, user: Any) -> None:  # noqa: ANN401 - a user of the app
    """Delete an invitation. Only an account with the invited address may do that."""
    _account, stored = await stored_user_of(user)
    team = await _team_of(token)
    async with db.session() as session:
        await session.delete(await _open_row(session, team, token, stored))


async def forget_expired_before(moment: datetime) -> int:
    """Delete the invitations that expired before a time. Return how many that were."""
    is_expired = TeamInvitation.expires_at < moment
    async with reading() as session:
        teams = (await session.scalars(sa.select(TeamInvitation.team_id).where(is_expired))).all()
    count = 0
    # One transaction for each team: whoever locks several at once can wait for one who does the
    # same in another order.
    for team_id in sorted(set(teams)):
        async with db.session() as session:
            # As lock() does it, because someone may send one of them again right now.
            hold = sa.update(Team).where(Team.id == team_id).values(id=Team.id)
            await session.execute(hold.execution_options(synchronize_session=False))
            gone = await session.scalars(
                sa.delete(TeamInvitation)
                .where(TeamInvitation.team_id == team_id, is_expired)
                .returning(TeamInvitation.id)
            )
            count += len(gone.all())
    return count


async def _count_mail(team: Team, by: Any, role: Role | None) -> None:  # noqa: ANN401 - a user
    """Count one mail for this person and one for the team, and raise if that is too many.

    Only for who may send it, so that nobody else can use up what a team may send.
    """
    sender = allowed(await look_up(team, by), role)
    limiter = require_app("karu_teams").rate_limiter
    for key, most in (
        (f"karu_teams:invitations:user:{sender.user_id}", MAILS_PER_PERSON),
        (f"karu_teams:invitations:team:{team.id}", MAILS_PER_TEAM),
    ):
        quota = await limiter.attempt(key, most, _HOUR)
        if not quota.allowed:
            raise TooManyAttemptsError(retry_after=max(1, math.ceil(quota.retry_after)))


async def _refuse_member(session: AsyncSession, team: Team, address: str) -> None:
    for spelling in {address, address_key(address)}:
        user = await user_with_address(spelling)
        if user is not None and await row_of(session, team, user) is not None:
            raise AlreadyMemberError(f"{address} is in the team {team.name!r} already.")


async def _row(session: AsyncSession, team: Team, invitation_id: str) -> TeamInvitation:
    query = sa.select(TeamInvitation).where(
        TeamInvitation.id == invitation_id, TeamInvitation.team_id == team.id
    )
    # An id from a form can hold what no database takes.
    can_be_one = invitation_id.isascii() and invitation_id.isalnum()
    row = (await session.scalars(query)).one_or_none() if can_be_one else None
    if row is None:
        raise LookupError(f"The team {team.name!r} has no invitation {invitation_id!r}.")
    return row


async def _find(token: str) -> tuple[Team, TeamInvitation] | None:
    """Return the usable invitation of a link, with its team."""
    async with reading() as session:
        return await _usable(session, token)


async def _usable(session: AsyncSession, token: str) -> tuple[Team, TeamInvitation] | None:
    query = (
        sa.select(Team, TeamInvitation)
        .join(TeamInvitation, TeamInvitation.team_id == Team.id)
        .where(TeamInvitation.token_hash == _hash(token))
    )
    found = (await session.execute(query)).one_or_none()
    if found is None or now() >= found[1].expires_at or _role_of(found[1]) is None:
        return None
    return found[0], found[1]


async def _team_of(token: str) -> Team:
    """Return the team of a link in a transaction of its own: to lock it, one must know it."""
    if (found := await _find(token)) is None:
        raise _unusable()
    return found[0]


async def _open_row(session: AsyncSession, team: Team, token: str, user: Any) -> TeamInvitation:  # noqa: ANN401
    """Lock the team, and return the invitation if it is still open and for this user."""
    try:
        await lock(session, team)
    except LookupError as exc:
        raise _unusable() from exc
    if (found := await _usable(session, token)) is None:  # answered while this one waited
        raise _unusable()
    address = address_of(user)
    if address is None or address_key(address) != found[1].email:
        raise ForbiddenError(_("This invitation is for another email address."))
    return found[1]


def _unusable() -> InvitationError:
    return InvitationError("This invitation doesn't exist, was answered or cancelled, or expired.")


def _role_of(row: TeamInvitation) -> Role | None:
    return current_settings().team_roles.get(row.role)


def _guarded_role(row: TeamInvitation | None) -> Role | None:
    """Return the role that someone must cover to replace or cancel an invitation.

    An expired one gives nobody anything, so everyone who manages members may do that.
    """
    return None if row is None or now() >= row.expires_at else _role_of(row)


async def _shown(team: Team, row: TeamInvitation) -> Invitation:
    return _invitation(team, row, await owner_of(row.inviter))


def _invitation(team: Team, row: TeamInvitation, inviter: Any) -> Invitation:  # noqa: ANN401
    return Invitation(
        id=row.id,
        team=team,
        email=row.email,
        role=_role_of(row),
        expires_at=row.expires_at,
        inviter=inviter,
    )


def _checked_address(email: str) -> str:
    """Return the address to invite as it is stored and compared, or raise if it can't be one."""
    address = address_key(Address(email).email)
    if len(address) > MAX_ADDRESS or not address.isprintable():
        raise ValueError(f"Invalid email address: {email!r}.")
    return address


def _new_end() -> datetime:
    return now() + timedelta(days=LIFETIME_DAYS)


def _hash(token: str) -> str:
    # A link can hold anything, also text that isn't valid Unicode.
    return hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()
