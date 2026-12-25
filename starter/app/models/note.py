"""Note model for the Karu starter application."""

from __future__ import annotations

from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from karu import orm

TITLE_LENGTH = 120
BODY_LENGTH = 10_000


class Note(orm.Timestamps, Base):
    """Persisted note record."""

    __tablename__ = "notes"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    title: Mapped[str]
    body: Mapped[str | None] = mapped_column(default=None)
