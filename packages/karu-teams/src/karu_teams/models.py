"""The tables of teams, with a Base of their own, so that they work beside any app's models."""

from __future__ import annotations

from datetime import datetime

import sqlalchemy as sa
from karu import orm
from karu.dates import now
from karu.orm import UtcDateTime
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu_teams.accounts import Account

__all__ = ["Team", "TeamMember"]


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
