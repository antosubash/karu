"""Contract tests for ``karu.auth.Users`` providers."""

from __future__ import annotations

import hmac
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

import pytest

from karu import model
from karu._internal.json import SecretStr
from karu.auth import ModelUsers, hash_remember_token
from karu.config import DatabaseConfig
from karu.db import DB, open_db
from karu.schema import Schema
from karu.testing.contracts import contract_users_provider


@model.dataclass(kw_only=True, slots=True, table="contract_users")
class _ContractUser(model.Model):
    id: Annotated[int | None, model.pk()] = None
    email: str
    password: Annotated[str, model.hidden()]
    remember_token_value: Annotated[str | None, model.hidden()] = None

    def auth_id(self) -> int | str:
        assert self.id is not None
        return self.id

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return self.remember_token_value

    def set_remember_token(self, token: str | None) -> None:
        self.remember_token_value = token


@model.dataclass(kw_only=True, slots=True, table="contract_str_users")
class _StringIdUser(model.Model):
    id: Annotated[str, model.pk()]
    mail_addr: str
    pw_hash: Annotated[str, model.hidden()]
    rem_tok: Annotated[str | None, model.hidden()] = None

    def auth_id(self) -> int | str:
        return self.id

    def auth_password(self) -> str:
        return self.pw_hash

    def remember_token(self) -> str | None:
        return self.rem_tok

    def set_remember_token(self, token: str | None) -> None:
        self.rem_tok = token


@dataclass(slots=True)
class _MemoryUser:
    id: int
    email: str
    password: str
    _remember_token: str | None = None

    def auth_id(self) -> int | str:
        return self.id

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return self._remember_token

    def set_remember_token(self, token: str | None) -> None:
        self._remember_token = token


class _MemoryUsers:
    """Reference in-memory ``Users`` provider verifying backend-agnostic contract portability."""

    def __init__(self, users: list[_MemoryUser]) -> None:
        self._by_id: dict[int, _MemoryUser] = {u.id: u for u in users}

    async def find_by_id(self, user_id: int | str) -> _MemoryUser | None:
        if isinstance(user_id, str) and user_id.isdigit():
            user_id = int(user_id)
        if not isinstance(user_id, int):
            return None
        return self._by_id.get(user_id)

    async def find_by_email(self, email: str) -> _MemoryUser | None:
        normalized = email.strip().lower()
        for user in self._by_id.values():
            if user.email.strip().lower() == normalized:
                return user
        return None

    async def find_by_remember_token(
        self, user_id: int | str, raw_token: str
    ) -> _MemoryUser | None:
        if not raw_token:
            return None
        candidate = await self.find_by_id(user_id)
        if candidate is None:
            return None
        stored = candidate.remember_token()
        if not stored:
            return None
        if not hmac.compare_digest(stored, hash_remember_token(raw_token)):
            return None
        return candidate

    async def update_remember_token(self, user: _MemoryUser, raw_token: str | None) -> None:
        hashed = hash_remember_token(raw_token) if raw_token is not None else None
        user.set_remember_token(hashed)

    async def update_password(self, user: _MemoryUser, hashed_password: str) -> None:
        user.password = hashed_password


def _open_sqlite(tmp_path: Path, name: str) -> DB:
    return open_db(DatabaseConfig(url=SecretStr(f"sqlite+aiosqlite:///{tmp_path / name}")))


async def test_users_contract_model_users_sqlite(tmp_path: Path) -> None:
    db = _open_sqlite(tmp_path, "users_int.db")
    try:
        schema = Schema(db)
        await schema.create(
            "contract_users",
            lambda t: (
                t.id(),
                t.string("email").unique(),
                t.string("password"),
                t.string("remember_token_value").nullable(),
            ),
        )
        created = await model.create(
            _ContractUser,
            {"email": "alice@example.test", "password": "$argon2id$initial-hash"},
            db=db,
        )
        provider = ModelUsers(_ContractUser, remember_token_col="remember_token_value", db=db)
        await contract_users_provider(
            provider,
            existing_user=created,
            existing_email="alice@example.test",
            missing_id=999_999,
        )
    finally:
        await db.close()


async def test_users_contract_model_users_custom_columns_str_pk(tmp_path: Path) -> None:
    db = _open_sqlite(tmp_path, "users_str.db")
    try:
        schema = Schema(db)
        await schema.create(
            "contract_str_users",
            lambda t: (
                t.string("id").primary(),
                t.string("mail_addr").unique(),
                t.string("pw_hash"),
                t.string("rem_tok").nullable(),
            ),
        )
        created = await model.create(
            _StringIdUser,
            {
                "id": "usr-42",
                "mail_addr": "bob@example.test",
                "pw_hash": "$argon2id$initial-str-hash",
            },
            db=db,
        )
        provider = ModelUsers(
            _StringIdUser,
            email_col="mail_addr",
            password_col="pw_hash",
            remember_token_col="rem_tok",
            db=db,
        )
        await contract_users_provider(
            provider,
            existing_user=created,
            existing_email="bob@example.test",
            missing_id="usr-missing",
        )
    finally:
        await db.close()


async def test_users_contract_memory_reference() -> None:
    user = _MemoryUser(id=7, email="carol@example.test", password="$argon2id$memory-hash")
    provider = _MemoryUsers([user])
    await contract_users_provider(
        provider,
        existing_user=user,
        existing_email="carol@example.test",
        missing_id=404,
    )


@pytest.mark.integration
async def test_users_contract_model_users_postgres(pg_schema_url: str) -> None:
    db = open_db(DatabaseConfig(url=SecretStr(pg_schema_url)))
    try:
        schema = Schema(db)
        await schema.create(
            "contract_users",
            lambda t: (
                t.id(),
                t.string("email").unique(),
                t.string("password"),
                t.string("remember_token_value").nullable(),
            ),
        )
        created = await model.create(
            _ContractUser,
            {"email": "alice-pg@example.test", "password": "$argon2id$initial-pg-hash"},
            db=db,
        )
        provider = ModelUsers(_ContractUser, remember_token_col="remember_token_value", db=db)
        await contract_users_provider(
            provider,
            existing_user=created,
            existing_email="alice-pg@example.test",
            missing_id=999_999,
        )
    finally:
        await db.close()
