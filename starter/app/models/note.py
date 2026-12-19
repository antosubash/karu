"""Note model for the Karu starter application."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from karu import model


@model.dataclass(kw_only=True, slots=True, table="notes")
class Note(model.Model):
    """Persisted note record."""

    id: Annotated[int | None, model.pk()] = None
    title: str
    body: str | None = None
    created_at: Annotated[datetime | None, model.created_at_col()] = None
    updated_at: Annotated[datetime | None, model.updated_at_col()] = None
