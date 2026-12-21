"""User model for {{app_name}} (implements Karu's Authenticatable protocol)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from karu import model


@model.dataclass(kw_only=True, slots=True, table="users")
class User(model.Model):
    """A persisted user account; ``password`` and the remember token are never serialized."""

    id: Annotated[int | None, model.pk()] = None
    name: str
    email: str
    password: Annotated[str, model.hidden()]
    remember_token_hash: Annotated[str | None, model.hidden()] = None
    email_verified_at: datetime | None = None
    created_at: Annotated[datetime | None, model.created_at_col()] = None
    updated_at: Annotated[datetime | None, model.updated_at_col()] = None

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
