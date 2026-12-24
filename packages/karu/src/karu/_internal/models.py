"""Telling SQLAlchemy models from other classes, without importing SQLAlchemy."""

from __future__ import annotations

from typing import Any

__all__ = ["is_mapped"]


def is_mapped(model_cls: Any) -> bool:
    """Return whether a class is mapped to a table by SQLAlchemy."""
    return isinstance(model_cls, type) and getattr(model_cls, "__mapper__", None) is not None
