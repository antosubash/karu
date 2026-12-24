"""The base class of every model in this app."""

from __future__ import annotations

from karu import orm
from sqlalchemy.orm import DeclarativeBase


class Base(orm.Model, DeclarativeBase):
    """Models inherit from this class, so that they know each other's tables."""
