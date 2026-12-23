"""Reusable backend-agnostic contract suite for ``karu.auth.Users`` providers."""

from __future__ import annotations

from karu.auth.contracts import Authenticatable
from karu.auth.users import Users, hash_remember_token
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
) -> None:
    """Verify ``Users`` lookup, remember-token rotation, and password update semantics."""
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

    # --- update_remember_token & find_by_remember_token ---
    await users.update_remember_token(existing_user, None)
    check(
        existing_user.remember_token() is None,
        "update_remember_token(user, None) must clear remember_token()",
    )
    check(
        await users.find_by_remember_token(uid, "any-token") is None,
        "find_by_remember_token() must return None when no token is stored",
    )

    token_a = "contract-remember-token-alpha"  # noqa: S105 - synthetic contract test token
    await users.update_remember_token(existing_user, token_a)
    stored_a = existing_user.remember_token()
    check(
        stored_a is not None and stored_a != token_a,
        "update_remember_token() must persist a hashed token, never plaintext",
    )
    check(
        stored_a == hash_remember_token(token_a),
        "update_remember_token() must store SHA-256 hash_remember_token(raw_token)",
    )

    found_a = await users.find_by_remember_token(uid, token_a)
    check(
        found_a is not None and found_a.auth_id() == uid,
        "find_by_remember_token() must resolve user with valid token",
    )

    found_a_str = await users.find_by_remember_token(str(uid), token_a)
    check(
        found_a_str is not None and found_a_str.auth_id() == uid,
        "find_by_remember_token() must resolve user when user_id is a string",
    )

    check(
        await users.find_by_remember_token(uid, "wrong-remember-token") is None,
        "find_by_remember_token() must reject an incorrect token",
    )
    check(
        await users.find_by_remember_token(uid, "") is None,
        "find_by_remember_token() must reject an empty token",
    )
    check(
        await users.find_by_remember_token(missing_id, token_a) is None,
        "find_by_remember_token() must return None for a missing user ID",
    )

    # Rotation invalidates the prior token
    token_b = "contract-remember-token-beta"  # noqa: S105 - synthetic contract test token
    await users.update_remember_token(existing_user, token_b)
    check(
        existing_user.remember_token() == hash_remember_token(token_b),
        "update_remember_token() must update remember_token() on rotation",
    )
    check(
        await users.find_by_remember_token(uid, token_a) is None,
        "rotating remember token must invalidate the previous token",
    )
    found_b = await users.find_by_remember_token(uid, token_b)
    check(
        found_b is not None and found_b.auth_id() == uid,
        "find_by_remember_token() must resolve user with the rotated token",
    )

    # Clearing persists across reloads
    await users.update_remember_token(existing_user, None)
    check(
        existing_user.remember_token() is None,
        "clearing remember token must set remember_token() to None",
    )
    check(
        await users.find_by_remember_token(uid, token_b) is None,
        "clearing remember token must invalidate the previously active token",
    )
    reloaded_after_clear = await users.find_by_id(uid)
    check(
        reloaded_after_clear is not None and reloaded_after_clear.remember_token() is None,
        "cleared remember token must persist when reloading user via find_by_id()",
    )

    # --- update_password ---
    new_hash = (
        f"{_CONTRACT_PASSWORD_HASH}_2"
        if existing_user.auth_password() == _CONTRACT_PASSWORD_HASH
        else _CONTRACT_PASSWORD_HASH
    )
    await users.update_password(existing_user, new_hash)
    check(
        existing_user.auth_password() == new_hash,
        "update_password() must update auth_password() on the user instance",
    )
    reloaded = await users.find_by_id(uid)
    check(
        reloaded is not None and reloaded.auth_password() == new_hash,
        "update_password() must persist the new password hash for subsequent lookups",
    )
