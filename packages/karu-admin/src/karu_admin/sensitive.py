"""Which columns the panel doesn't show as they are, or can't use as text."""

from __future__ import annotations

from collections.abc import Iterator
from itertools import combinations
from typing import Any

import sqlalchemy as sa
from karu.log import is_secret_key
from karu.strings import snake
from sqlalchemy.orm import ColumnProperty, InstrumentedAttribute

__all__ = ["is_secret", "is_text", "names_secret"]

# Besides the names that Karu's log leaves out: they stand for a secret in another form.
_SECRET_WORDS = frozenset(
    {
        "digest",
        "hash",
        "jwt",
        "mnemonic",
        "otp",
        "passcode",
        "pin",
        "pwd",
        "recovery",
        "salt",
        "totp",
    }
)
# A "key" or "code" alone says nothing, as in ``postal_code``, so these count as a whole.
_SECRET_NAMES = (
    *("encryption_key", "master_key", "signing_key"),
    *("auth_code", "backup_code", "login_code", "mfa_code", "reset_code", "security_code"),
    *("two_factor_code", "two_factor_key", "two_factor_seed", "verification_code"),
    "seed_phrase",
)
_SECRET_PARTS = ("passphrase", "passwd", "password", "secret")


def is_secret(attr: ColumnProperty[Any]) -> bool:
    """Return whether a field or its column has a name that stands for a secret."""
    return any(names_secret(str(name)) for name in (attr.key, *(c.key for c in attr.columns)))


def names_secret(name: str) -> bool:
    """Return whether any part of a name stands for a secret, such as in ``password_hash``."""
    given = snake(name).split("_")
    single = [word.removesuffix("s") for word in given]
    return (
        any(part in "".join(given) for part in _SECRET_PARTS)
        or not _SECRET_WORDS.isdisjoint(single)
        or any(
            is_secret_key(run, extra_secret_keys=_SECRET_NAMES)
            for words in (given, single)
            for run in _runs(words)
        )
    )


def _runs(words: list[str]) -> Iterator[str]:
    """Return every part of a name: ``a_b_c`` has ``a``, ``a_b``, ``a_b_c``, ``b`` and so on."""
    for start, end in combinations(range(len(words) + 1), 2):
        yield "_".join(words[start:end])


def is_text(column: InstrumentedAttribute[Any]) -> bool:
    # An enum is stored as text too, but compares with its members only.
    return isinstance(column.type, sa.String) and not isinstance(column.type, sa.Enum)
