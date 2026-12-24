"""CSPRNG string, password, UUID4, clock-aware UUIDv7, and lowercase ULID generators."""

from __future__ import annotations

import secrets
import string
import uuid

from karu.dates import now as date_now

_ALNUM = string.ascii_letters + string.digits
_SYMBOLS = "!@#$%^&*()-_=+[]{}|;:,.<>?"
_CROCKFORD_LOWER = "0123456789abcdefghjkmnpqrstvwxyz"
_MASK_48 = (1 << 48) - 1
_MASK_12 = (1 << 12) - 1
_MASK_62 = (1 << 62) - 1

__all__ = [
    "password",
    "random",
    "ulid",
    "uuid4",
    "uuid7",
]


def _timestamp_ms() -> int:
    ms = int(date_now().timestamp() * 1000)
    return max(0, ms) & _MASK_48


def random(length: int = 16) -> str:
    """Generate a cryptographically random alphanumeric string."""
    if length < 0:
        raise ValueError("length must be non-negative")
    return "".join(secrets.choice(_ALNUM) for _ in range(length))


def password(
    length: int = 20,
    *,
    letters: bool = True,
    numbers: bool = True,
    symbols: bool = True,
) -> str:
    """Generate a cryptographically random password honoring requested character sets."""
    if length < 1:
        raise ValueError("length must be at least 1")
    pools: list[str] = []
    if letters:
        pools.append(string.ascii_letters)
    if numbers:
        pools.append(string.digits)
    if symbols:
        pools.append(_SYMBOLS)
    if not pools:
        raise ValueError("At least one character class must be enabled")

    alphabet = "".join(pools)
    chars: list[str] = []
    if length >= len(pools):
        chars.extend(secrets.choice(pool) for pool in pools)
    while len(chars) < length:
        chars.append(secrets.choice(alphabet))

    # Fisher-Yates shuffle backed by secrets.randbelow.
    for i in range(len(chars) - 1, 0, -1):
        j = secrets.randbelow(i + 1)
        chars[i], chars[j] = chars[j], chars[i]
    return "".join(chars)


def uuid4() -> str:
    """Return a canonical lowercase UUIDv4 string."""
    return str(uuid.uuid4())


def uuid7() -> str:
    """Return an RFC 9562 UUIDv7 string timestamped via karu.dates.now()."""
    ts_ms = _timestamp_ms()
    rand_bytes = secrets.token_bytes(10)
    rand_a = int.from_bytes(rand_bytes[:2], "big") & _MASK_12
    rand_b = int.from_bytes(rand_bytes[2:], "big") & _MASK_62
    value = (ts_ms << 80) | (0x7 << 76) | (rand_a << 64) | (0x2 << 62) | rand_b
    return str(uuid.UUID(int=value))


def ulid() -> str:
    """Return a lowercase 26-character Crockford Base32 ULID via karu.dates.now()."""
    ts_ms = _timestamp_ms()
    rand_80 = int.from_bytes(secrets.token_bytes(10), "big")
    value = (ts_ms << 80) | rand_80
    chars = [""] * 26
    for idx in range(25, -1, -1):
        chars[idx] = _CROCKFORD_LOWER[value & 0x1F]
        value >>= 5
    return "".join(chars)
