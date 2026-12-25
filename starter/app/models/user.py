"""User model for the Karu starter app implementing Authenticatable and MustVerifyEmail."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import Mapped, mapped_column, validates

from app.models.base import Base
from karu import dates as karu_date
from karu import orm


class User(orm.Timestamps, Base):
    """Persisted user account implementing explicit Karu auth protocols."""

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

    def auth_email(self) -> str:
        return self.email

    def has_verified_email(self) -> bool:
        return self.email_verified_at is not None

    def mark_email_as_verified(self) -> None:
        self.email_verified_at = karu_date.now()
