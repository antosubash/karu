"""The tables of the package. Its Base is its own, so that it works beside any app's models."""

from __future__ import annotations

from karu import orm
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(orm.Model, DeclarativeBase):
    """The base class of the package's models."""


class AdminMember(orm.Timestamps, Base):
    """A user of the app who may enter the panel, as the account was when they were let in."""

    __tablename__ = "admin_members"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    user_id: Mapped[str]
    email: Mapped[str]
    account_created_at: Mapped[str | None] = mapped_column(default=None)
