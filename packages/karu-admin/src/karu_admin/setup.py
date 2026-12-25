"""First-run setup state, readiness checks, and shared user-account creation."""

from __future__ import annotations

import inspect
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Literal

import sqlalchemy as sa
from karu import App, db, require_app, services_of
from karu.auth import Authenticatable, ModelUsers, MustVerifyEmail, Users
from karu.dates import now
from karu.db import DBError, UniqueViolationError
from karu.hash import PasswordRule
from karu.orm import hidden_fields
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from karu_admin.access import add_member
from karu_admin.history import of_setup
from karu_admin.models import AdminMember, AdminSetup
from karu_admin.resources import names_secret
from karu_admin.settings import Settings

__all__ = [
    "PASSWORD_RULE",
    "SETUP_LINK_LIFETIME",
    "AccountCreationError",
    "Readiness",
    "SetupClosedError",
    "SetupState",
    "UnsupportedUserModelError",
    "UserFields",
    "complete_setup_existing_user",
    "complete_setup_new_user",
    "create_user_account",
    "field_label",
    "grant_member_and_close_setup",
    "is_valid_email",
    "required_user_fields",
    "setup_state",
    "setup_url",
]

SETUP_LINK_LIFETIME = timedelta(minutes=30)
"""How long a signed link from ``admin:setup`` stays valid."""

_SETUP_SLOT = "primary"

# What browsers accept in the email field of the sign-in page, as the HTML standard defines it.
_LABEL = r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?"
_EMAIL = re.compile(rf"[a-zA-Z0-9.!#$%&'*+/=?^_`{{|}}~-]+@{_LABEL}(?:\.{_LABEL})*")

PASSWORD_RULE = PasswordRule().min(8).max(255)
"""Password strength rule shared by ``admin:grant`` and the first-run setup wizard."""

type SetupState = Literal["closed", "not_ready", "open"]


class SetupClosedError(Exception):
    """Initial panel setup has already completed or is disabled."""


class AccountCreationError(ValueError):
    """An account could not be created from the supplied fields."""


class UnsupportedUserModelError(AccountCreationError):
    """The app's user model cannot be created interactively by ``karu-admin``."""

    def __init__(
        self,
        message: str,
        *,
        model_name: str = "",
        missing_fields: tuple[str, ...] = (),
    ) -> None:
        super().__init__(message)
        self.model_name = model_name
        self.missing_fields = missing_fields


@dataclass(frozen=True, slots=True)
class Readiness:
    """What must be in place before the first admin can be set up."""

    has_key: bool
    has_users: bool
    has_tables: bool

    @property
    def is_ready(self) -> bool:
        return self.has_key and self.has_users and self.has_tables


@dataclass(frozen=True, slots=True)
class UserFields:
    """Required non-credential fields of the app's user model."""

    texts: tuple[str, ...]
    flags: tuple[str, ...]


def is_valid_email(email: str) -> bool:
    """Return whether ``email`` matches what HTML email inputs accept."""
    return bool(_EMAIL.fullmatch(email))


def field_label(name: str) -> str:
    """Turn a model attribute name into a readable prompt or label."""
    return name.replace("_", " ").capitalize()


def required_user_fields(users: Users[Any]) -> UserFields:
    """Return the required text and boolean fields of ``users`` besides email and password.

    Only a ``ModelUsers`` whose model names its fields in the constructor (such as ``orm.Model``)
    can be filled interactively. Required hidden or encrypted columns are never prompted for.
    """
    if not isinstance(users, ModelUsers):
        raise UnsupportedUserModelError("Create the account in the app first.")
    name, columns = users.model.__name__, sa.inspect(users.model).columns
    parameters = inspect.signature(users.model).parameters.values()
    if any(p.kind is p.VAR_KEYWORD for p in parameters):
        raise UnsupportedUserModelError(
            f"Create the {name} in the app first: this command can't.",
            model_name=name,
        )
    hidden = hidden_fields(users.model)
    required = [p.name for p in parameters if p.default is p.empty]
    given = {users.email_field, users.password_field}
    required = [n for n in required if n not in given]
    texts = tuple(
        n
        for n in required
        if n not in hidden
        and n in columns
        and not _is_secret_field(n, columns[n])
        and _type_of(columns[n]) is str
    )
    flags = tuple(
        n
        for n in required
        if n not in hidden
        and n in columns
        and not _is_secret_field(n, columns[n])
        and _type_of(columns[n]) is bool
    )
    other = tuple(n for n in required if n not in texts and n not in flags)
    if other:
        raise UnsupportedUserModelError(
            f"A new {name} also needs {', '.join(other)}, which this command can't "
            "ask for. Create the account in the app first.",
            model_name=name,
            missing_fields=other,
        )
    return UserFields(texts=texts, flags=flags)


async def create_user_account(
    users: ModelUsers[Any],
    email: str,
    password_hash: str,
    values: Mapping[str, Any],
) -> Authenticatable:
    """Create a user, mark its email verified when supported, and re-read it as stored."""
    payload: dict[str, Any] = dict(values)
    payload[users.email_field] = email
    payload[users.password_field] = password_hash
    created = await users.create(**payload)
    if isinstance(created, MustVerifyEmail):
        await users.mark_email_as_verified(created)
    # Re-read as stored: some databases round creation timestamps.
    found = await users.find_by_email(email)
    if found is None:
        raise AccountCreationError("The account was saved, but the app doesn't find it.")
    return found


async def setup_state(app: App) -> tuple[SetupState, Readiness]:
    """Return whether initial setup is closed, not ready, or open, alongside readiness details."""
    has_key = app.encrypter is not None
    has_users = app.users is not None
    closed = Readiness(has_key=has_key, has_users=has_users, has_tables=True)
    if not services_of(Settings).uses_default_access:
        return "closed", closed

    # Fast path for already-configured apps: avoids schema introspection and SQLite write locks.
    fast_closed = await _is_closed_fast()
    if fast_closed:
        return "closed", closed

    migrator = app.migrator()
    tables = set(await migrator.schema.tables())
    if "admin_members" in tables:
        async with db.session() as session:
            if await session.scalar(select(AdminMember.id).limit(1)) is not None:
                return "closed", closed
    if "admin_setup" in tables:
        async with db.session() as session:
            if await session.scalar(select(AdminSetup.slot).limit(1)) is not None:
                return "closed", closed

    has_tables = {"admin_members", "admin_setup"} <= tables and not any(
        not m.ran for m in await migrator.status()
    )
    ready = Readiness(has_key=has_key, has_users=has_users, has_tables=has_tables)
    return ("open" if ready.is_ready else "not_ready"), ready


def setup_url(app: App) -> str:
    """Build a short-lived signed URL for ``admin.setup``."""
    return app.urls.temporary_signed_route("admin.setup", SETUP_LINK_LIFETIME)


async def grant_member_and_close_setup(
    users: Users[Any], account: Authenticatable, email: str
) -> None:
    """Add ``account`` as a member and record setup completion in one atomic transaction."""
    app = require_app("karu_admin")
    has_setup = await app.migrator().schema.has_table("admin_setup")
    stored_email = _stored_email(users, account, email)
    user_id = str(account.auth_id())
    async with db.session():
        await add_member(users, account, stored_email)
        if has_setup:
            try:
                async with db.session() as setup_session:
                    if await setup_session.get(AdminSetup, _SETUP_SLOT) is None:
                        setup_session.add(
                            AdminSetup(
                                slot=_SETUP_SLOT,
                                user_id=user_id,
                                email=stored_email,
                                completed_at=now(),
                            )
                        )
            except UniqueViolationError:
                pass


async def complete_setup_new_user(
    users: ModelUsers[Any],
    email: str,
    password_hash: str,
    values: Mapping[str, Any],
) -> Authenticatable:
    """Atomically claim setup, create the first admin user, grant access, and record history."""
    async with db.session() as session:
        await _claim_slot(session, email)
        created = await create_user_account(users, email, password_hash, values)
        stored_email = _stored_email(users, created, email)
        user_id = str(created.auth_id())
        await _finalize_claim(session, users, created, user_id, stored_email)
        return created


async def complete_setup_existing_user(
    users: Users[Any],
    account: Authenticatable,
    email: str,
) -> Authenticatable:
    """Atomically claim setup for an existing user, grant access, and record history."""
    stored_email = _stored_email(users, account, email)
    user_id = str(account.auth_id())
    async with db.session() as session:
        await _claim_slot(session, stored_email)
        await _finalize_claim(session, users, account, user_id, stored_email)
        return account


async def _is_closed_fast() -> bool:
    """Check whether an admin or setup claim already exists using read-only queries."""
    try:
        async with db.session(read_only=True) as session:
            if await session.scalar(select(AdminMember.id).limit(1)) is not None:
                return True
    except DBError:
        return False
    try:
        async with db.session(read_only=True) as session:
            return await session.scalar(select(AdminSetup.slot).limit(1)) is not None
    except DBError:
        return False


async def _claim_slot(session: AsyncSession, email: str) -> None:
    if await session.scalar(select(AdminMember.id).limit(1)) is not None:
        raise SetupClosedError("Setup is already complete.")
    try:
        async with db.session() as claim_session:
            claim_session.add(
                AdminSetup(slot=_SETUP_SLOT, user_id="", email=email, completed_at=now())
            )
    except UniqueViolationError as exc:
        raise SetupClosedError("Setup is already complete.") from exc


async def _finalize_claim(
    session: AsyncSession,
    users: Users[Any],
    account: Authenticatable,
    user_id: str,
    stored_email: str,
) -> None:
    claim = await session.get_one(AdminSetup, _SETUP_SLOT)
    claim.user_id = user_id
    claim.email = stored_email
    await add_member(users, account, stored_email)
    session.add(of_setup(user_id, stored_email))


def _stored_email(users: Users[Any], account: Authenticatable, fallback: str) -> str:
    return str(getattr(account, users.email_field)) if isinstance(users, ModelUsers) else fallback


def _is_secret_field(name: str, column: sa.Column[Any]) -> bool:
    return names_secret(name) or names_secret(str(column.name))


def _type_of(column: sa.Column[Any]) -> type[Any] | None:
    try:
        return column.type.python_type
    except NotImplementedError:
        return None
