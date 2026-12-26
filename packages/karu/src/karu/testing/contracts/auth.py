"""Reusable backend-agnostic contract suite for ``karu.auth.Users`` providers."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from karu.auth.contracts import Authenticatable, EmailVerifier, MustVerifyEmail
from karu.auth.users import Users
from karu.testing.contracts._helpers import require_capability as check

__all__ = ["contract_users_provider"]

_CONTRACT_PASSWORD_HASH = (
    "$argon2id$v=19$m=8192,t=1,p=1$Y29udHJhY3RzYWx0$Y29udHJhY3RwYXNzd29yZGhhc2g"  # noqa: S105
)


async def contract_users_provider[U: Authenticatable](
    users: Users[U],
    *,
    existing_user: U,
    existing_email: str,
    missing_id: int | str = 999_999,
    missing_email: str = "missing-contract-user@example.test",
    change_email: Callable[[U, str], Awaitable[object]] | None = None,
) -> None:
    """Verify ``Users`` lookup, remember-token rotation, and password update semantics.

    For a provider that is an ``EmailVerifier`` too, pass an ``existing_user`` without a verified
    address, and ``change_email(user, email)``, which stores another address for the user.
    """
    check(isinstance(users, Users), "provider must satisfy karu.auth.Users")
    check(
        isinstance(existing_user, Authenticatable),
        "existing_user must satisfy karu.auth.Authenticatable",
    )

    uid = existing_user.auth_id()

    # --- find_by_id ---
    by_id = await users.find_by_id(uid)
    check(by_id is not None, "find_by_id() must return the existing user")
    check(
        by_id is not None and by_id.auth_id() == uid,
        "find_by_id() returned user with mismatched auth_id()",
    )

    by_str_id = await users.find_by_id(str(uid))
    check(
        by_str_id is not None and by_str_id.auth_id() == uid,
        "find_by_id(str(id)) must coerce/resolve stringified user IDs",
    )

    check(
        await users.find_by_id(missing_id) is None,
        "find_by_id() must return None for a missing user ID",
    )

    # --- find_by_email ---
    by_email = await users.find_by_email(existing_email)
    check(
        by_email is not None and by_email.auth_id() == uid,
        "find_by_email() must return the existing user for exact email",
    )

    normalized_lookup = await users.find_by_email(f"  {existing_email.upper()}  ")
    check(
        normalized_lookup is not None and normalized_lookup.auth_id() == uid,
        "find_by_email() must normalize surrounding whitespace and case",
    )

    check(
        await users.find_by_email(missing_email) is None,
        "find_by_email() must return None for an unknown email",
    )

    # --- update_remember_token ---
    stored: list[str | None] = []
    for token in ("contract-token-alpha", "contract-token-beta", None):
        await users.update_remember_token(existing_user, token)
        stored.append(existing_user.remember_token())
        reloaded = await users.find_by_id(uid)
        check(
            reloaded is not None and reloaded.remember_token() == stored[-1],
            "update_remember_token() must persist the token and update the user instance",
        )
    check(
        bool(stored[0]) and bool(stored[1]) and stored[0] != stored[1],
        "update_remember_token() must store a different value for a new token",
    )
    check(stored[2] is None, "update_remember_token(user, None) must clear remember_token()")

    # --- update_password ---
    new_hash = (
        f"{_CONTRACT_PASSWORD_HASH}_2"
        if existing_user.auth_password() == _CONTRACT_PASSWORD_HASH
        else _CONTRACT_PASSWORD_HASH
    )
    check(
        await users.update_password(existing_user, new_hash) is True,
        "update_password() must return True once the hash is stored",
    )
    check(
        existing_user.auth_password() == new_hash,
        "update_password() must update auth_password() on the user instance",
    )
    reloaded = await users.find_by_id(uid)
    check(
        reloaded is not None and reloaded.auth_password() == new_hash,
        "update_password() must persist the new password hash for subsequent lookups",
    )
    # A change made through a second copy, which ``existing_user`` may not know about.
    other_copy = reloaded or existing_user
    check(
        await users.update_password(other_copy, f"{new_hash}_3", verified=new_hash) is True,
        "update_password(verified=...) must replace the hash it names",
    )
    replaced = await users.update_password(existing_user, "$never-stored", verified=new_hash)
    reloaded = await users.find_by_id(uid)
    check(
        replaced is False and reloaded is not None and reloaded.auth_password() == f"{new_hash}_3",
        "update_password(verified=...) must compare with the stored hash, not the one on the user",
    )

    if change_email is not None:
        await _check_email_verifier(users, uid, change_email)


async def _check_email_verifier[U: Authenticatable](
    users: Users[U], uid: int | str, change_email: Callable[[U, str], Awaitable[object]]
) -> None:
    if not isinstance(users, EmailVerifier):
        raise AssertionError("provider must have mark_email_as_verified()")

    async def load() -> U:
        user = await users.find_by_id(uid)
        if user is None or not isinstance(user, MustVerifyEmail):
            raise AssertionError("existing_user must satisfy karu.auth.MustVerifyEmail")
        return user

    async def is_verified() -> bool:
        user = await load()
        return isinstance(user, MustVerifyEmail) and user.has_verified_email()

    check(not await is_verified(), "existing_user must not have a verified address yet")
    before = await load()
    await change_email(await load(), "changed-contract-user@example.test")
    check(
        await users.mark_email_as_verified(before) is False and not await is_verified(),
        "mark_email_as_verified() must return False and store nothing after the address changed",
    )
    check(
        await users.mark_email_as_verified(await load()) is not False and await is_verified(),
        "mark_email_as_verified() must store the verification of the current address",
    )
