"""Polymorphic comment (belongs to a Card or a Board through a morph relation)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from karu import model


def _user() -> type[Any]:
    from kanban.models.user import User

    return User


@model.dataclass(kw_only=True, slots=True, table="comments")
class Comment(model.Model):
    id: Annotated[int | None, model.pk()] = None
    user_id: int
    body: str
    commentable_type: str
    commentable_id: int
    created_at: Annotated[datetime | None, model.created_at_col()] = None
    updated_at: Annotated[datetime | None, model.updated_at_col()] = None
    author: Annotated[Any, model.BelongsTo(target=_user, foreign_key="user_id")] = None
    commentable: Annotated[Any, model.MorphTo(morph_name="commentable")] = None
