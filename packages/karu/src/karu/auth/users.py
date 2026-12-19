"""User provider protocol and karu.model-backed ModelUsers implementation."""

from __future__ import annotations

import contextlib
import hashlib
import hmac
from typing import Any, Protocol, get_args, runtime_checkable

from karu import model
from karu._internal.scope import require_app
from karu.auth.contracts import Authenticatable
from karu.db.connection import DB
from karu.db.dialect import validate_identifier

__all__ = ["ModelUsers", "Users", "hash_remember_token"]


def hash_remember_token(raw_token: str) -> str:
    """Return the SHA-256 hex digest of a raw remember-me token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


@runtime_checkable
class Users[U](Protocol):
    """Repository protocol abstracting user lookup and credential updates."""

    async def find_by_id(self, user_id: int | str) -> U | None: ...

    async def find_by_email(self, email: str) -> U | None: ...

    async def find_by_remember_token(self, user_id: int | str, raw_token: str) -> U | None: ...

    async def update_remember_token(self, user: U, raw_token: str | None) -> None: ...

    async def update_password(self, user: U, hashed_password: str) -> None: ...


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
        self._remember_token_col = validate_identifier(remember_token_col)
        self._db = db

    def _resolve_db(self) -> DB:
        if self._db is not None:
            return self._db
        db: DB = require_app("karu.auth.ModelUsers").db
        return db

    def _coerce_id(self, user_id: int | str) -> int | str:
        if isinstance(user_id, str) and user_id.isdigit():
            pk_type = self._spec.field_types.get(self._spec.pk_field)
            if pk_type is int or int in get_args(pk_type):
                return int(user_id)
        return user_id

    async def find_by_id(self, user_id: int | str) -> U | None:
        pk = self._coerce_id(user_id)
        found: U | None = await model.find(self._model_cls, pk, db=self._resolve_db())
        return found

    async def find_by_email(self, email: str) -> U | None:
        normalized = email.strip().lower()
        found: U | None = (
            await model.query(self._model_cls, db=self._resolve_db())
            .where(self._email_col, normalized)
            .first()
        )
        return found

    async def find_by_remember_token(self, user_id: int | str, raw_token: str) -> U | None:
        if not raw_token:
            return None
        candidate = await self.find_by_id(user_id)
        if candidate is None or not isinstance(candidate, Authenticatable):
            return None
        stored_hash = candidate.remember_token()
        if not stored_hash:
            return None
        expected_hash = hash_remember_token(raw_token)
        if not hmac.compare_digest(stored_hash, expected_hash):
            return None
        return candidate

    async def update_remember_token(self, user: U, raw_token: str | None) -> None:
        if not isinstance(user, Authenticatable):
            raise TypeError(f"User {type(user).__name__} must implement Authenticatable.")
        hashed = hash_remember_token(raw_token) if raw_token is not None else None
        user.set_remember_token(hashed)
        db = self._resolve_db()
        await (
            db.table(self._spec.table)
            .where(self._spec.pk_column, user.auth_id())
            .update({self._remember_token_col: hashed})
        )

    async def update_password(self, user: U, hashed_password: str) -> None:
        if not isinstance(user, Authenticatable):
            raise TypeError(f"User {type(user).__name__} must implement Authenticatable.")
        db = self._resolve_db()
        await (
            db.table(self._spec.table)
            .where(self._spec.pk_column, user.auth_id())
            .update({self._password_col: hashed_password})
        )
        target: Any = user
        if hasattr(target, self._password_col):
            with contextlib.suppress(AttributeError):
                setattr(target, self._password_col, hashed_password)
