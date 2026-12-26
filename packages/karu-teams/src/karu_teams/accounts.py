"""Ties what is stored for a user to one account, and not only to its id.

SQLite can give the id of a deleted user to the next one who signs up. So a table of this package
stores when the account was made beside its id, and a row counts only while both are the same.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from karu import db, require_app
from karu.auth import ApiToken, ModelUsers, MustVerifyEmail, Users

__all__ = [
    "Account",
    "AccountError",
    "account_of",
    "address_key",
    "address_of",
    "is_unproven",
    "owner_of",
    "owners_of",
    "stored_account_of",
    "stored_user_of",
    "user_with_address",
    "user_with_id",
]


@dataclass(frozen=True, slots=True)
class Account:
    """One account of the app's users, in the form that the tables store."""

    user_id: str
    created_at: str | None
    """None if the user model has no ``created_at``. Then only the id tells accounts apart."""

    is_dated: bool = True
    """False if the user model has a ``created_at``, but this account has no time in it."""

    def owns(self, stored: Account) -> bool:
        """Return whether what is stored for an account belongs to this one.

        Nothing belongs to an account without its time: it could be a new one with an old id.
        """
        return self.is_dated and self == stored


class AccountError(ValueError):
    """Nothing can be stored for a user: the account is gone, or has no time in ``created_at``."""


async def account_of(user: Any) -> Account | None:  # noqa: ANN401 - whoever is signed in
    """Return the account of a user, or None for anyone who isn't one of the app's users.

    An app can sign in others too, such as an API token or a customer from another table. Their
    ids can be the same as those of users.
    """
    users = require_app("karu_teams").users
    if users is None or user is None or isinstance(user, ApiToken):
        return None
    return _account(user) if await _is_from(users, user) else None


async def stored_account_of(user: Any) -> Account:  # noqa: ANN401 - see account_of()
    """Return the account of a user to store something for.

    It raises an error if the account isn't saved, or has nothing in its ``created_at``.
    """
    return (await stored_user_of(user))[0]


async def stored_user_of(user: Any) -> tuple[Account, Any]:  # noqa: ANN401 - see account_of()
    """Return ``stored_account_of()``, and the user as the database has them now."""
    account = await account_of(user)
    stored = None if account is None else await user_with_id(account.user_id)
    if account is None or type(stored) is not type(user) or _account(stored) != account:
        raise AccountError(
            f"This {type(user).__name__} is not an account that Options(users=...) finds. Save it "
            "first, or load it again if it changed since."
        )
    if not account.is_dated:
        raise AccountError(
            f"This {type(user).__name__} has no date and time in created_at, so it can't be told "
            "apart from an earlier account with the same id. Fill created_at first."
        )
    return account, stored


async def user_with_id(user_id: int | str) -> Any | None:  # noqa: ANN401 - a user of the app
    """Return whoever has this id now, which can be someone else than the one it was stored for.

    Look up every user with this or ``user_with_address()``. They ask the primary database: a
    replica that is behind doesn't know a new account, and would make a member look like nobody.
    """
    users = require_app("karu_teams").users
    if users is None:
        return None
    with db.writer():
        return await users.find_by_id(user_id)


async def user_with_address(email: str) -> Any | None:  # noqa: ANN401 - a user of the app
    """Return the user with an email address. See ``user_with_id()``."""
    users = require_app("karu_teams").users
    if users is None:
        return None
    with db.writer():
        return await users.find_by_email(email)


async def owner_of(stored: Account) -> Any | None:  # noqa: ANN401 - a user of the app
    """Return the user whose account was stored, or None if that account is gone."""
    user = await user_with_id(stored.user_id)
    account = await account_of(user)
    return user if account is not None and account.owns(stored) else None


async def owners_of(stored_accounts: Sequence[Account]) -> dict[Account, Any]:
    """Return a map of stored accounts to their living users, batching queries when possible."""
    unique = list(dict.fromkeys(stored_accounts))
    if not unique:
        return {}
    users = require_app("karu_teams").users
    if users is None:
        return {}
    if isinstance(users, ModelUsers):
        with db.writer():
            loaded = await users.find_by_ids([account.user_id for account in unique])
        by_id: dict[str, Any] = {}
        for user in loaded:
            if (
                (account := _account(user)) is not None
                and isinstance(user, users.model)
                and _shares_ids(type(user), users.model)
            ):
                by_id[account.user_id] = (user, account)
        matched: dict[Account, Any] = {}
        for stored in unique:
            pair = by_id.get(stored.user_id)
            if pair is not None and pair[1].owns(stored):
                matched[stored] = pair[0]
        return matched
    matched = {}
    for stored in unique:
        if (user := await owner_of(stored)) is not None:
            matched[stored] = user
    return matched


def is_unproven(user: Any) -> bool:  # noqa: ANN401 - a user of the app
    """Return whether nobody ever proved that the address of this account is theirs.

    Anyone can sign up with someone else's address, so ask before you give such an account rights.
    """
    return isinstance(user, MustVerifyEmail) and not user.has_verified_email()


def address_of(user: Any) -> str | None:  # noqa: ANN401 - a user of the app
    """Return the email address of a user, for people to read. It gives no rights."""
    users = require_app("karu_teams").users
    if isinstance(users, ModelUsers):
        address = getattr(user, users.email_field, None)
    elif isinstance(user, MustVerifyEmail):
        address = user.auth_email()
    else:
        address = getattr(user, "email", None)
    return None if address is None else str(address)


def address_key(address: str) -> str:
    """Return an email address in the form in which two of them are compared.

    That is without spaces around it and in lower case, as Karu stores the addresses of users.
    """
    plain = address.strip()
    # The Kelvin sign is the one character outside ASCII whose lower case is a plain letter, "k".
    # Whoever has an address with it would otherwise pass for the owner of the plain one.
    return plain if "\u212a" in plain else plain.lower()


async def _is_from(users: Users[Any], user: Any) -> bool:  # noqa: ANN401 - see account_of()
    if isinstance(users, ModelUsers):
        return isinstance(user, users.model) and _shares_ids(type(user), users.model)
    if (user_id := _id_of(user)) is None:
        return False
    return type(await user_with_id(user_id)) is type(user)


def _shares_ids(kind: type[Any], model: type[Any]) -> bool:
    """Return whether a subclass of the user model has its rows in the table of that model.

    One that is mapped as concrete has a table, and so ids, of its own. So have its subclasses.
    """
    for mapper in sa.inspect(kind).iterate_to_root():
        if mapper.class_ is model:
            return True
        if mapper.concrete:
            return False
    return False


def _account(user: Any) -> Account | None:  # noqa: ANN401 - see account_of()
    user_id = _id_of(user)
    if user_id is None:
        return None
    created_at = _created_at(user)
    is_dated = created_at is not None or not hasattr(user, "created_at")
    return Account(str(user_id), created_at, is_dated)


def _id_of(user: Any) -> int | str | None:  # noqa: ANN401 - see account_of()
    auth_id = getattr(user, "auth_id", None)
    return auth_id() if callable(auth_id) else None


def _created_at(user: Any) -> str | None:  # noqa: ANN401 - see account_of()
    value = getattr(user, "created_at", None)
    if not isinstance(value, datetime):
        return None
    aware = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    return aware.isoformat()
