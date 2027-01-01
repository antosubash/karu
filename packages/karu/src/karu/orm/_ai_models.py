"""SQLAlchemy ``orm.Model`` definitions for ``DatabaseConversationStore`` tables.

These models map directly onto ``ai_conversations`` and ``ai_messages`` so apps can query
saved conversations with ``db.session()`` or list them in ``karu-contrib[admin]`` via
``Resource(AIConversation)`` and ``Resource(AIMessage)``.
"""

from __future__ import annotations

from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu import orm

__all__ = ["AIConversation", "AIMessage"]


class _AIBase(orm.Model, DeclarativeBase):
    """Declarative base for Karu's saved AI conversation tables."""


class AIConversation(_AIBase):
    """Persisted row of the ``ai_conversations`` table."""

    __tablename__ = "ai_conversations"

    id: Mapped[str] = mapped_column(sa.String(191), primary_key=True)
    scope: Mapped[str | None] = mapped_column(sa.String(191), default=None)
    family: Mapped[str] = mapped_column(sa.String(64))
    revision: Mapped[str] = mapped_column(sa.String(64))
    title: Mapped[str | None] = mapped_column(sa.Text, default=None)
    metadata_json: Mapped[str | None] = mapped_column(sa.Text, default=None)
    record_json: Mapped[str] = mapped_column(sa.Text)
    updated_at: Mapped[datetime] = mapped_column(orm.UtcDateTime)


class AIMessage(_AIBase):
    """Persisted row of the ``ai_messages`` table."""

    __tablename__ = "ai_messages"

    id: Mapped[str] = mapped_column(sa.String(64), primary_key=True)
    parent_id: Mapped[str | None] = mapped_column(sa.String(64), default=None)
    family: Mapped[str] = mapped_column(sa.String(64))
    message_json: Mapped[str] = mapped_column(sa.Text)
