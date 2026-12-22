"""Reusable backend-agnostic contract suite for ``karu.hash.Hasher`` drivers."""

from __future__ import annotations

from karu.hash.hasher import MAX_BCRYPT_BYTES, MAX_PASSWORD_BYTES, Hasher
from karu.testing.contracts._helpers import require_capability as check

__all__ = ["contract_hasher"]


async def contract_hasher(hasher: Hasher) -> None:
    """Verify make, check, salting, needs_rehash, dummy_check, and length bounds."""
    sample = "correct-horse-battery-staple"
    first = await hasher.make(sample)
    second = await hasher.make(sample)

    check(isinstance(first, str) and bool(first), "make() must return a non-empty hash string")
    check(first != sample, "make() must not return plaintext")
    check(first != second, "make() must use a unique salt per call")

    check(await hasher.check(sample, first) is True, "check() must verify first hash")
    check(await hasher.check(sample, second) is True, "check() must verify second hash")
    check(
        await hasher.check("wrong-input", first) is False,
        "check() must reject wrong input",
    )
    check(await hasher.check(sample, "") is False, "check() must reject empty hash")
    check(
        await hasher.check(sample, "not-a-valid-hash") is False,
        "check() must reject malformed hash",
    )

    check(hasher.needs_rehash(first) is False, "fresh hash must not need rehash")
    check(hasher.needs_rehash("") is True, "empty hash must need rehash")
    check(hasher.needs_rehash("$unknown$invalid") is True, "unknown hash must need rehash")

    await hasher.dummy_check()

    limit = MAX_BCRYPT_BYTES if hasher.driver == "bcrypt" else MAX_PASSWORD_BYTES
    too_long = "x" * (limit + 1)
    raised = False
    try:
        await hasher.make(too_long)
    except ValueError:
        raised = True
    check(raised, f"make() must reject passwords exceeding {limit} UTF-8 bytes")
    check(
        await hasher.check(too_long, first) is False,
        "check() must return False for overlong passwords",
    )
