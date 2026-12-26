"""The tables of teams, with a Base of their own, so that they work beside any app's models."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import datetime

import sqlalchemy as sa
from karu import db, orm
from karu.dates import now
from karu.orm import UtcDateTime
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu_teams.accounts import Account

__all__ = ["Team", "TeamMember", "reading"]


class Base(orm.Model, DeclarativeBase):
    """The base class of the package's models."""


class Team(orm.UlidKey, Base):
    """A group of users with rows of their own. Make one with ``create_team()``."""

    __tablename__ = "teams"

    name: Mapped[str]
    slug: Mapped[str]
    """The team in addresses. It ends with random letters, and stays when the name changes."""

    created_at: Mapped[datetime] = mapped_column(UtcDateTime, init=False, insert_default=now)


class TeamMember(Base):
    """An account of a user in a team. It counts only while that account exists."""

    __tablename__ = "teams_members"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    team_id: Mapped[str] = mapped_column(sa.ForeignKey("teams.id"))
    user_id: Mapped[str]
    account_created_at: Mapped[str | None]
    role: Mapped[str]
    joined_at: Mapped[datetime] = mapped_column(UtcDateTime, init=False, insert_default=now)

    @property
    def account(self) -> Account:
        """The account that joined."""
        return Account(self.user_id, self.account_created_at)


@asynccontextmanager
async def reading() -> AsyncGenerator[AsyncSession]:
    """Open a session to look at teams and members.

    It asks the primary database, because a replica can miss who was just removed. It is read-only,
    because SQLite would make every other session wait.
    """
    with db.writer():
        async with db.session(read_only=True) as session:
            yield session
