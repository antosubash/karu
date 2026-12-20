"""Board, Column and Card models (belongsTo / hasMany / many-to-many / morph relations)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from karu import model


def _user() -> type[Any]:
    from kanban.models.user import User

    return User


def _comment() -> type[Any]:
    from kanban.models.comment import Comment

    return Comment


def _activity() -> type[Any]:
    from kanban.models.activity import Activity

    return Activity


def _column() -> type[Any]:
    return Column


def _card() -> type[Any]:
    return Card


def _board() -> type[Any]:
    return Board


@model.dataclass(kw_only=True, slots=True, table="boards")
class Board(model.Model):
    id: Annotated[int | None, model.pk()] = None
    owner_id: int
    name: str
    slug: str
    description: str | None = None
    created_at: Annotated[datetime | None, model.created_at_col()] = None
    updated_at: Annotated[datetime | None, model.updated_at_col()] = None
    owner: Annotated[Any, model.BelongsTo(target=_user, foreign_key="owner_id")] = None
    columns: Annotated[Any, model.HasMany(target=_column, foreign_key="board_id")] = None
    cards: Annotated[Any, model.HasMany(target=_card, foreign_key="board_id")] = None
    members: Annotated[
        Any,
        model.BelongsToMany(
            target=_user,
            table="board_user",
            foreign_pivot_key="board_id",
            related_pivot_key="user_id",
            pivot_columns=("role",),
        ),
    ] = None
    comments: Annotated[Any, model.MorphMany(target=_comment, morph_name="commentable")] = None
    activities: Annotated[Any, model.HasMany(target=_activity, foreign_key="board_id")] = None


@model.dataclass(kw_only=True, slots=True, table="columns")
class Column(model.Model):
    id: Annotated[int | None, model.pk()] = None
    board_id: int
    name: str
    position: int = 0
    created_at: Annotated[datetime | None, model.created_at_col()] = None
    updated_at: Annotated[datetime | None, model.updated_at_col()] = None
    board: Annotated[Any, model.BelongsTo(target=_board, foreign_key="board_id")] = None
    cards: Annotated[Any, model.HasMany(target=_card, foreign_key="column_id")] = None


@model.dataclass(kw_only=True, slots=True, table="cards")
class Card(model.Model):
    id: Annotated[int | None, model.pk()] = None
    board_id: int
    column_id: int
    assignee_id: int | None = None
    title: str
    description: str | None = None
    position: int = 0
    version: int = 1
    created_at: Annotated[datetime | None, model.created_at_col()] = None
    updated_at: Annotated[datetime | None, model.updated_at_col()] = None
    deleted_at: Annotated[datetime | None, model.soft_delete_col()] = None
    board: Annotated[Any, model.BelongsTo(target=_board, foreign_key="board_id")] = None
    column: Annotated[Any, model.BelongsTo(target=_column, foreign_key="column_id")] = None
    assignee: Annotated[Any, model.BelongsTo(target=_user, foreign_key="assignee_id")] = None
    comments: Annotated[Any, model.MorphMany(target=_comment, morph_name="commentable")] = None
    activities: Annotated[Any, model.MorphMany(target=_activity, morph_name="subject")] = None
