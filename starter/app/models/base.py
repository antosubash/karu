"""The base class of every model in this app."""

from __future__ import annotations

from sqlalchemy.orm import DeclarativeBase

from karu import orm


class Base(orm.Model, DeclarativeBase):
    """Models inherit from this class, so that they know each other's tables."""
