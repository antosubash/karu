"""User provider protocol and karu.model-backed ModelUsers implementation."""

from __future__ import annotations

import hashlib
from typing import Any, cast, get_args

from karu import model
from karu._internal.scope import require_app
from karu.auth.contracts import (
    Authenticatable,
    MustVerifyEmail,
    Users,
    authenticatable_type_error,
)
from karu.db.connection import DB
from karu.db.dialect import validate_identifier
from karu.db.query import Query

__all__ = ["ModelUsers", "Users", "hash_remember_token"]


def hash_remember_token(raw_token: str) -> str:
    """Return the SHA-256 hex digest of a raw remember-me token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


class ModelUsers[U]:
    """Users provider over a karu.model dataclass storing SHA-256 remember token hashes."""

    def __init__(
        self,
        model_cls: type[U],
        *,
        email_col: str = "email",
        password_col: str = "password",  # noqa: S107 - column name
        remember_token_col: str = "remember_token",  # noqa: S107 - column name
        db: DB | None = None,
    ) -> None:
        self._model_cls = model_cls
        self._spec = model.model_spec(model_cls)
        self._email_col = validate_identifier(email_col)
        self._password_col = validate_identifier(password_col)
        fields = {column: field for field, column in self._spec.field_to_column.items()}
        self._email_field = fields.get(self._email_col, self._email_col)
        self._password_field = fields.get(self._password_col, self._password_col)
        self._remember_token_col = validate_identifier(remember_token_col)
        self._db = db

    def _resolve_db(self) -> DB:
        if self._db is not None:
            return self._db
        db: DB = require_app("karu.auth.ModelUsers").db
        return db

    def _coerce_id(self, user_id: int | str) -> int | str | None:
        """Convert an id to the key's type; None if it can't be one, such as another table's."""
        pk_type = self._spec.field_types.get(self._spec.pk_field)
        types = get_args(pk_type) or (pk_type,)
        if str in types:
            return user_id if type(user_id) in types else str(user_id)
        if int in types and isinstance(user_id, str):
            try:
                return int(user_id)
            except ValueError:
                return None
        return user_id

    async def find_by_id(self, user_id: int | str) -> U | None:
        pk = self._coerce_id(user_id)
        if pk is None:
            return None
        found: U | None = await model.find(self._model_cls, pk, db=self._resolve_db())
        return found

    async def find_by_email(self, email: str) -> U | None:
        """Find the user by the address as typed or in lower case.

        Store addresses in lower case: one saved as ``Ada@Example.com`` is only found when typed
        exactly like that, because ``lower(column)`` couldn't use the column's index.
        """
        typed = email.strip()
        matches: list[U] = (
            await model.query(self._model_cls, db=self._resolve_db())
            .where_in(self._email_col, sorted({typed, typed.lower()}))
            .get()
        )
        exact = (u for u in matches if getattr(u, self._email_field) == typed)
        return next(exact, matches[0] if matches else None)

    def _require_own(self, user: U) -> Authenticatable:
        if not isinstance(user, Authenticatable):
            raise authenticatable_type_error(user)
        # The id of a user from another table would name someone else's row here.
        if type(user) is not self._model_cls:
            stores = self._model_cls.__name__
            raise TypeError(
                f"This ModelUsers stores {stores}, not {type(user).__name__}: use the provider "
                f"for {type(user).__name__}."
            )
        return user

    def _row(self, user: U) -> Query:
        user_id = self._require_own(user).auth_id()
        return self._resolve_db().table(self._spec.table).where(self._spec.pk_column, user_id)

    async def update_remember_token(self, user: U, raw_token: str | None) -> None:
        hashed = hash_remember_token(raw_token) if raw_token is not None else None
        await self._row(user).update({self._remember_token_col: hashed})
        cast(Authenticatable, user).set_remember_token(hashed)

    async def update_password(
        self, user: U, hashed_password: str, *, verified: str | None = None
    ) -> bool:
        row = self._row(user)
        if verified is not None:
            row = row.where(self._password_col, verified)
        if not await row.update({self._password_col: hashed_password}):
            return False
        setattr(user, self._password_field, hashed_password)
        return True

    async def mark_email_as_verified(self, user: U) -> None:
        if not isinstance(user, MustVerifyEmail):
            raise TypeError(f"User {type(user).__name__} must implement MustVerifyEmail.")
        self._require_own(user)
        before = {field: getattr(user, field) for field in self._spec.field_to_column}
        user.mark_email_as_verified()
        changes = {
            field: getattr(user, field)
            for field, value in before.items()
            if getattr(user, field) != value
        }
        if changes:
            await model.update(user, changes, db=self._resolve_db())
