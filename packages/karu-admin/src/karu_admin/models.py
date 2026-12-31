"""The tables of the package. Its Base is its own, so that it works beside any app's models."""

from __future__ import annotations

from datetime import datetime
from typing import ClassVar

from karu import orm
from karu.orm import UtcDateTime
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(orm.Model, DeclarativeBase):
    """The base class of the package's models."""

    __audit__: ClassVar[bool] = False


class AdminMember(orm.Timestamps, Base):
    """A user of the app who may enter the panel, as the account was when they were let in."""

    __tablename__ = "admin_members"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    user_id: Mapped[str]
    email: Mapped[str]
    account_created_at: Mapped[str | None] = mapped_column(default=None)


class AdminTaskRun(Base):
    """How the last run of a scheduled task went. ``task`` is its ``task_id()``."""

    __tablename__ = "admin_task_runs"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    task: Mapped[str]
    status: Mapped[str]
    started_at: Mapped[datetime] = mapped_column(UtcDateTime)
    seen_at: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None)
    """When the scheduler last started, ended or skipped the task. A run by hand doesn't count."""

    succeeded_at: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None)
    duration_ms: Mapped[float | None] = mapped_column(default=None)
    error: Mapped[str | None] = mapped_column(default=None)


class AdminChange(Base):
    """What someone did in the panel. Without a user it was a command."""

    __tablename__ = "admin_changes"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    made_at: Mapped[datetime] = mapped_column(UtcDateTime)
    action: Mapped[str]
    target: Mapped[str]
    """The record's key as in addresses, or the name of what isn't a record."""

    section: Mapped[str | None] = mapped_column(default=None)
    fields: Mapped[str | None] = mapped_column(default=None)
    user_id: Mapped[str | None] = mapped_column(default=None)
    user_name: Mapped[str | None] = mapped_column(default=None)


class AdminSetup(Base):
    """Records that initial panel setup completed, keeping the wizard closed for good."""

    __tablename__ = "admin_setup"

    slot: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[str]
    email: Mapped[str]
    completed_at: Mapped[datetime] = mapped_column(UtcDateTime)
