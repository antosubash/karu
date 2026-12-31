"""User provider protocol and the ModelUsers implementation, which reads users from a model."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from typing import Any

from karu._internal.scope import require_app
from karu.auth._user_rows import UserRows
from karu.auth.contracts import (
    Authenticatable,
    MustVerifyEmail,
    Users,
    authenticatable_type_error,
    ensure_authenticatable_class,
)
from karu.db.connection import DB

__all__ = ["ModelUsers", "Users", "hash_remember_token"]


def hash_remember_token(raw_token: str) -> str:
    """Return the SHA-256 hex digest of a raw remember-me token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


class ModelUsers[U: Authenticatable]:
    """Users provider over a model class, storing SHA-256 remember token hashes.

    ``email_col`` and the others take the name of a column or of the model's field.
    """

    def __init__(
        self,
        model_cls: type[U],
        *,
        email_col: str = "email",
        password_col: str = "password",  # noqa: S107 - column name
        remember_token_col: str = "remember_token",  # noqa: S107 - column name
        two_factor_col: str = "two_factor_credentials",
        db: DB | None = None,
    ) -> None:
        self._model_cls = model_cls
        self._rows = UserRows(model_cls)
        ensure_authenticatable_class(model_cls)
        self._email_field = self._rows.field(email_col)
        self._password_field = self._rows.field(password_col)
        self._remember_token_field = self._rows.field(remember_token_col)
        self._two_factor_field = self._rows.field(two_factor_col)
        self._db = db

    @property
    def model(self) -> type[U]:
        """The class of the users, for code that creates one."""
        return self._model_cls

    @property
    def email_field(self) -> str:
        """The model's field that holds the email address."""
        return self._email_field

    @property
    def password_field(self) -> str:
        """The model's field that holds the password hash."""
        return self._password_field

    @property
    def remember_token_field(self) -> str | None:
        """The model's field that holds the remember token, or None: nobody can stay logged in."""
        return self._remember_token_field if self._rows.has(self._remember_token_field) else None

    def _resolve_db(self) -> DB:
        if self._db is not None:
            return self._db
        db: DB = require_app("karu.auth.ModelUsers").db
        return db

    async def create(self, **fields: Any) -> U:
        """Save a new user where this provider reads them, with the address in lower case.

        The password must be hashed already.
        """
        if isinstance(email := fields.get(self._email_field), str):
            fields[self._email_field] = email.strip().lower()
        created = self._model_cls(**fields)
        async with self._resolve_db().session() as session:
            session.add(created)
        return created

    async def find_by_id(self, user_id: int | str) -> U | None:
        found: U | None = await self._rows.find(self._resolve_db(), user_id)
        return found

    async def find_by_ids(self, user_ids: Iterable[int | str]) -> list[U]:
        """Return all users matching any of ``user_ids`` in batched queries."""
        found: list[U] = await self._rows.find_many(self._resolve_db(), list(user_ids))
        return found

    async def find_by_email(self, email: str) -> U | None:
        """Find the user by the address as typed or in lower case.

        Store addresses in lower case: one saved as ``Ada@Example.com`` is only found when typed
        exactly like that, because ``lower(column)`` couldn't use the column's index.
        """
        typed = email.strip()
        matches: list[U] = await self._rows.find_by(
            self._resolve_db(), self._email_field, sorted({typed, typed.lower()})
        )
        exact = (u for u in matches if getattr(u, self._email_field) == typed)
        return next(exact, matches[0] if matches else None)

    def _require_own(self, user: U) -> Authenticatable:
        if not isinstance(user, Authenticatable):
            raise authenticatable_type_error(user)
        if not self._rows.owns(user):
            stores = self._model_cls.__name__
            raise TypeError(
                f"This ModelUsers stores {stores}, not {type(user).__name__}: use the provider "
                f"for {type(user).__name__}."
            )
        return user

    async def update_remember_token(self, user: U, raw_token: str | None) -> None:
        own = self._require_own(user)
        hashed = hash_remember_token(raw_token) if raw_token is not None else None
        await self._rows.update(self._resolve_db(), user, self._remember_token_field, hashed)
        own.set_remember_token(hashed)

    async def update_password(
        self, user: U, hashed_password: str, *, verified: str | None = None
    ) -> bool:
        self._require_own(user)
        db, field = self._resolve_db(), self._password_field
        return await self._rows.update(db, user, field, hashed_password, old=verified)

    async def mark_email_as_verified(self, user: U) -> bool:
        if not isinstance(user, MustVerifyEmail):
            raise TypeError(f"{type(user).__name__} must implement MustVerifyEmail.")
        self._require_own(user)
        before = self._rows.values(user)
        user.mark_email_as_verified()
        after = self._rows.values(user)
        changes = {
            field: value
            for field, value in after.items()
            if field not in before or before[field] != value
        }
        if not changes or await self._rows.save(
            self._resolve_db(), user, changes, unless_changed=self._email_field
        ):
            return True
        for field in changes:
            setattr(user, field, before.get(field))
        return False

    async def update_two_factor(
        self,
        user: U,
        credentials: Any | None,
        *,
        expected_payload: str | None = None,
        rotate_remember_token: str | None = None,
    ) -> U | None:
        """Atomically persist encrypted two-factor credentials using compare-and-swap."""
        from karu.auth.two_factor import TwoFactorCredentials
        from karu.crypt.types import MissingKeyError
        from karu.orm._records import cas_update_columns

        own = self._require_own(user)
        if not self._rows.has(self._two_factor_field):
            raise ValueError(
                f"{self._model_cls.__name__} has no column {self._two_factor_field!r}."
            )
        app = require_app("karu.auth.ModelUsers.update_two_factor")
        encrypter = getattr(app, "encrypter", None)
        if credentials is not None:
            if encrypter is None:
                raise MissingKeyError("Two-factor authentication requires APP_KEY.")
            payload: str | None = (
                credentials.encrypt(encrypter)
                if isinstance(credentials, TwoFactorCredentials)
                else str(credentials)
            )
        else:
            payload = None

        updates: dict[str, Any] = {self._two_factor_field: payload}
        hashed_remember: str | None = None
        if rotate_remember_token is not None and self.remember_token_field is not None:
            hashed_remember = hash_remember_token(rotate_remember_token)
            updates[self.remember_token_field] = hashed_remember

        changed = await cas_update_columns(
            self._resolve_db(),
            user,
            updates,
            expected_field=self._two_factor_field,
            expected_value=expected_payload,
        )
        if not changed:
            return None
        if hashed_remember is not None:
            own.set_remember_token(hashed_remember)
        return user
