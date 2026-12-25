"""Who may enter the panel: the users in ``admin_members``, and nobody else."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from karu import db, require_app
from karu.auth import Authenticatable, ModelUsers, Users
from karu.db import UniqueViolationError
from sqlalchemy import delete, func, select

from karu_admin.models import AdminMember

__all__ = ["add_member", "has_membership", "is_member", "members", "remove_member"]


async def is_member(current: Authenticatable) -> bool:
    """Return whether a user was let in with ``admin:grant``.

    The id alone isn't enough: a database can give the id of a deleted user to the next one who
    signs up. So the address must still belong to this user, and the account must be as old as the
    one that was let in.
    """
    users = require_app("karu_admin").users
    if users is None:
        return False
    async with db.session() as session:  # not from a replica, so that admin:revoke counts at once
        query = select(AdminMember).where(AdminMember.user_id == str(current.auth_id()))
        member = await session.scalar(query)
    if member is None or member.account_created_at != _created_at(current):
        return False
    owner = await users.find_by_email(member.email)
    return (
        owner is not None
        and type(owner) is type(current)
        and str(owner.auth_id()) == member.user_id
    )


async def has_membership(user_id: object) -> bool:
    """Return whether someone was let in with this id, whether or not it still counts."""
    async with db.session() as session:  # not from a replica, as in is_member()
        query = select(AdminMember.id).where(AdminMember.user_id == str(user_id))
        return await session.scalar(query) is not None


async def add_member(users: Users[Any], user: Authenticatable, email: str) -> None:
    """Let a user in who was found by ``email``. Doing it again saves what is true now."""
    if isinstance(users, ModelUsers):  # as the account has it, which can differ in upper case
        email = getattr(user, users.email_field)
    user_id, created_at = str(user.auth_id()), _created_at(user)
    try:
        async with db.session() as session:
            member = await session.scalar(select(AdminMember).where(AdminMember.user_id == user_id))
            if member is None:
                new = AdminMember(user_id=user_id, email=email, account_created_at=created_at)
                session.add(new)
            else:
                member.email, member.account_created_at = email, created_at
    except UniqueViolationError:  # another process added the same user at this moment
        await add_member(users, user, email)


async def remove_member(user_id: int | str | None, email: str) -> list[str]:
    """Shut a user out, found by id or by the address they had. Return the ids that were in."""
    same = func.lower(AdminMember.email) == email.lower()
    if user_id is not None:
        same |= AdminMember.user_id == str(user_id)
    async with db.session() as session:
        gone = await session.scalars(delete(AdminMember).where(same).returning(AdminMember.user_id))
        return list(gone)


async def members() -> list[AdminMember]:
    """Return everyone who was let in, oldest first."""
    async with db.session(read_only=True) as session:
        return list(await session.scalars(select(AdminMember).order_by(AdminMember.id)))


def _created_at(user: Authenticatable) -> str | None:
    """Return when an account was made, if its model has the usual ``created_at``."""
    value = getattr(user, "created_at", None)
    if not isinstance(value, datetime):
        return None
    aware = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    return aware.isoformat()
