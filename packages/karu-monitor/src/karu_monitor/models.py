"""SQLAlchemy ORM models for ``karu-monitor`` tables."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, DateTime, Float, Index, Integer, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

__all__ = ["MonitorAggregate", "MonitorBase", "MonitorEntry", "MonitorEntryTag"]


class MonitorBase(DeclarativeBase):
    """Base class for tables owned by ``karu-monitor``."""


class MonitorEntry(MonitorBase):
    """One recorded activity event (request, SQL query, exception, etc.)."""

    __tablename__ = "monitor_entries"
    __table_args__ = (
        Index("ix_monitor_entries_type_occurred", "type", "occurred_at"),
        Index("ix_monitor_entries_type_family_occurred", "type", "family_hash", "occurred_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    batch_id: Mapped[str] = mapped_column(String(36), index=True)
    family_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    type: Mapped[str] = mapped_column(String(32), index=True)
    status: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    duration_ms: Mapped[float | None] = mapped_column(Float, nullable=True, index=True)
    user_id: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    summary: Mapped[str] = mapped_column(String(500))
    content: Mapped[dict[str, Any]] = mapped_column(JSON)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class MonitorEntryTag(MonitorBase):
    """Searchable tag attached to a ``MonitorEntry``."""

    __tablename__ = "monitor_entry_tags"
    __table_args__ = (Index("ix_monitor_entry_tags_tag_entry", "tag", "entry_id"),)

    entry_id: Mapped[str] = mapped_column(String(36), primary_key=True, index=True)
    tag: Mapped[str] = mapped_column(String(255), primary_key=True, index=True)


class MonitorAggregate(MonitorBase):
    """Time-bucketed production rollup for Pulse-style charts and leaderboards."""

    __tablename__ = "monitor_aggregates"
    __table_args__ = (
        Index("ix_monitor_aggregates_period_type_bucket", "period", "type", "bucket"),
    )

    bucket: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    period: Mapped[int] = mapped_column(Integer, primary_key=True)
    type: Mapped[str] = mapped_column(String(32), primary_key=True)
    key_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    key: Mapped[str] = mapped_column(String(500))
    count: Mapped[int] = mapped_column(BigInteger)
    sum_value: Mapped[float] = mapped_column(Float)
    max_value: Mapped[float] = mapped_column(Float)
