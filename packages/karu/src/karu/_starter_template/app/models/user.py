"""User model for {{app_name}} (implements Karu's Authenticatable protocol)."""

from __future__ import annotations

from datetime import datetime

from karu import orm
from sqlalchemy.orm import Mapped, mapped_column, validates

from app.models.base import Base


class User(orm.Timestamps, Base):
    """A persisted user account; ``password`` and the remember token are never serialized."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]
    email: Mapped[str]
    password: Mapped[str] = mapped_column(info=orm.HIDDEN)
    remember_token_hash: Mapped[str | None] = mapped_column(info=orm.HIDDEN, default=None)
    email_verified_at: Mapped[datetime | None] = mapped_column(default=None)

    @validates("email")
    def _lower_email(self, _name: str, email: str) -> str:
        """A login looks for the address in lower case."""
        return email.lower()

    def auth_id(self) -> int:
        return self.id

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return self.remember_token_hash

    def set_remember_token(self, token: str | None) -> None:
        self.remember_token_hash = token
