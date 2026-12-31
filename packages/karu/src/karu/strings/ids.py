"""CSPRNG string, password, UUID4, clock-aware UUIDv7, and lowercase ULID generators."""

from __future__ import annotations

import secrets
import string
import threading
import uuid
from weakref import WeakKeyDictionary

from karu._internal.scope import current_app
from karu.dates import now as date_now

_ALNUM = string.ascii_letters + string.digits
_SYMBOLS = "!@#$%^&*()-_=+[]{}|;:,.<>?"
_CROCKFORD_LOWER = "0123456789abcdefghjkmnpqrstvwxyz"
_MASK_48 = (1 << 48) - 1
_MASK_12 = (1 << 12) - 1
_MASK_62 = (1 << 62) - 1
_MASK_74 = (1 << 74) - 1
_MASK_80 = (1 << 80) - 1


class _MonotonicState:
    """Per-App monotonic timestamp/random counter for UUIDv7 and ULID."""

    __slots__ = (
        "_lock",
        "_ulid_last_ms",
        "_ulid_last_rand",
        "_uuid7_last_ms",
        "_uuid7_last_rand",
    )

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._uuid7_last_ms = -1
        self._uuid7_last_rand = 0
        self._ulid_last_ms = -1
        self._ulid_last_rand = 0

    def next_uuid7(self) -> tuple[int, int]:
        with self._lock:
            ts_ms = _timestamp_ms()
            if ts_ms == self._uuid7_last_ms or ts_ms == self._uuid7_last_ms - 1:
                ts_ms = self._uuid7_last_ms
                next_rand = self._uuid7_last_rand + 1
                if next_rand > _MASK_74:
                    ts_ms = (ts_ms + 1) & _MASK_48
                    next_rand = int.from_bytes(secrets.token_bytes(10), "big") & _MASK_74
            else:
                next_rand = int.from_bytes(secrets.token_bytes(10), "big") & _MASK_74
            self._uuid7_last_ms = ts_ms
            self._uuid7_last_rand = next_rand
            return ts_ms, next_rand

    def next_ulid(self) -> tuple[int, int]:
        with self._lock:
            ts_ms = _timestamp_ms()
            if ts_ms == self._ulid_last_ms or ts_ms == self._ulid_last_ms - 1:
                ts_ms = self._ulid_last_ms
                next_rand = self._ulid_last_rand + 1
                if next_rand > _MASK_80:
                    ts_ms = (ts_ms + 1) & _MASK_48
                    next_rand = int.from_bytes(secrets.token_bytes(10), "big")
            else:
                next_rand = int.from_bytes(secrets.token_bytes(10), "big")
            self._ulid_last_ms = ts_ms
            self._ulid_last_rand = next_rand
            return ts_ms, next_rand


_APP_STATES: WeakKeyDictionary[object, _MonotonicState] = WeakKeyDictionary()
_APP_STATES_LOCK = threading.Lock()


def _state_for_current_app() -> _MonotonicState | None:
    app = current_app()
    if app is None:
        return None
    state = _APP_STATES.get(app)
    if state is not None:
        return state
    with _APP_STATES_LOCK:
        state = _APP_STATES.get(app)
        if state is None:
            state = _MonotonicState()
            _APP_STATES[app] = state
        return state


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
    """Return an RFC 9562 UUIDv7 string monotonic per App within each millisecond."""
    state = _state_for_current_app()
    if state is not None:
        ts_ms, rand_74 = state.next_uuid7()
    else:
        ts_ms = _timestamp_ms()
        rand_74 = int.from_bytes(secrets.token_bytes(10), "big") & _MASK_74

    rand_a = (rand_74 >> 62) & _MASK_12
    rand_b = rand_74 & _MASK_62
    value = (ts_ms << 80) | (0x7 << 76) | (rand_a << 64) | (0x2 << 62) | rand_b
    return str(uuid.UUID(int=value))


def ulid() -> str:
    """Return a lowercase 26-character Crockford Base32 ULID monotonic per App per millisecond."""
    state = _state_for_current_app()
    if state is not None:
        ts_ms, rand_80 = state.next_ulid()
    else:
        ts_ms = _timestamp_ms()
        rand_80 = int.from_bytes(secrets.token_bytes(10), "big")

    value = (ts_ms << 80) | rand_80
    chars = [""] * 26
    for idx in range(25, -1, -1):
        chars[idx] = _CROCKFORD_LOWER[value & 0x1F]
        value >>= 5
    return "".join(chars)
