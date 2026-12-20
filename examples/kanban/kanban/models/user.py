"""User model implementing Karu's explicit auth protocols."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from karu import date as karu_date
from karu import model


def _board() -> type[Any]:
    from kanban.models.board import Board

    return Board


@model.dataclass(kw_only=True, slots=True, table="users")
class User(model.Model):
    """A person who can own boards and be invited to others."""

    id: Annotated[int | None, model.pk()] = None
    name: str
    email: str
    password: Annotated[str, model.hidden()]
    remember_token_hash: Annotated[str | None, model.hidden()] = None
    email_verified_at: datetime | None = None
    created_at: Annotated[datetime | None, model.created_at_col()] = None
    updated_at: Annotated[datetime | None, model.updated_at_col()] = None
    boards: Annotated[
        Any,
        model.BelongsToMany(
            target=_board,
            table="board_user",
            foreign_pivot_key="user_id",
            related_pivot_key="board_id",
            pivot_columns=("role",),
        ),
    ] = None

    def auth_id(self) -> int | str:
        if self.id is None:
            raise ValueError("Cannot authenticate an unsaved User without an id.")
        return self.id

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return self.remember_token_hash

    def set_remember_token(self, token: str | None) -> None:
        self.remember_token_hash = token

    def auth_email(self) -> str:
        return self.email

    def has_verified_email(self) -> bool:
        return self.email_verified_at is not None

    def mark_email_as_verified(self) -> None:
        self.email_verified_at = karu_date.now()
