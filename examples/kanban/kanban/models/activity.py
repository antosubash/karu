"""Activity log row (morph subject: card or board)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from karu import model


@model.dataclass(kw_only=True, slots=True, table="activities")
class Activity(model.Model):
    id: Annotated[int | None, model.pk()] = None
    board_id: int
    user_id: int | None = None
    action: str
    subject_type: str
    subject_id: int
    meta: Annotated[dict[str, Any] | None, model.json_col()] = None
    created_at: Annotated[datetime | None, model.created_at_col()] = None
    updated_at: Annotated[datetime | None, model.updated_at_col()] = None
    subject: Annotated[Any, model.MorphTo(morph_name="subject")] = None
