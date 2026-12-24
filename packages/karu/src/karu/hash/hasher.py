"""Bounded async password hasher supporting Argon2id and bcrypt with zero global state."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from argon2.low_level import error_to_str, lib

from karu.config.models import HashingConfig

__all__ = ["MAX_BCRYPT_BYTES", "MAX_PASSWORD_BYTES", "Hasher"]

MAX_PASSWORD_BYTES = 1024
MAX_BCRYPT_BYTES = 72
MIN_BCRYPT_ROUNDS = 4
MAX_BCRYPT_ROUNDS = 31
_BCRYPT_PREFIXES = ("$2a$", "$2b$", "$2y$")
_ARGON2_OUT_OF_RESOURCES = {
    error_to_str(lib.ARGON2_MEMORY_ALLOCATION_ERROR),
    error_to_str(lib.ARGON2_THREAD_FAIL),
}
_DUMMY_PASSWORD = "__karu_dummy_password__"  # noqa: S105


def _import_bcrypt() -> Any:
    try:
        import bcrypt
    except ImportError as exc:
        raise RuntimeError(
            "bcrypt driver requires the optional dependency: pip install 'karu[bcrypt]'."
        ) from exc
    return bcrypt


def _verify_argon2(hasher: PasswordHasher, hashed: str, password: str) -> bool | None:
    """Return whether the password matches, or None if the hash is damaged."""
    try:
        return bool(hasher.verify(hashed, password))
    except VerifyMismatchError:
        return False
    except VerificationError as exc:
        if str(exc) in _ARGON2_OUT_OF_RESOURCES:
            raise  # says nothing about the password
        return None
    except ValueError:
        return None


def _hash_bcrypt(pw_bytes: bytes, rounds: int) -> str:
    bcrypt = _import_bcrypt()
    return str(bcrypt.hashpw(pw_bytes, bcrypt.gensalt(rounds=rounds)).decode("ascii"))


def _verify_bcrypt(pw_bytes: bytes, hashed: str) -> bool | None:
    """Return whether the password matches, or None if the hash is damaged."""
    bcrypt = _import_bcrypt()
    try:
        return bool(bcrypt.checkpw(pw_bytes, hashed.encode("ascii")))
    except ValueError:
        return None


def _bcrypt_cost(hashed: str) -> int | None:
    parts = hashed.split("$")
    if len(parts) < 4:
        return None
    try:
        return int(parts[2])
    except ValueError:
        return None


class Hasher:
    """Async password hasher owning a dedicated bounded ThreadPoolExecutor."""

    def __init__(
        self,
        cfg: HashingConfig | None = None,
        *,
        bcrypt_rounds: int | None = None,
    ) -> None:
        self._cfg = cfg if cfg is not None else HashingConfig()
        driver = self._cfg.driver.strip().lower()
        if driver == "argon2":
            driver = "argon2id"
        if driver not in ("argon2id", "bcrypt"):
            raise ValueError(f"Unsupported hashing driver: {self._cfg.driver!r}.")
        self._driver = driver
        self._bcrypt_rounds = int(
            self._cfg.bcrypt_rounds if bcrypt_rounds is None else bcrypt_rounds
        )
        if self._driver == "bcrypt" and not (
            MIN_BCRYPT_ROUNDS <= self._bcrypt_rounds <= MAX_BCRYPT_ROUNDS
        ):
            raise ValueError(
                f"bcrypt rounds must be between {MIN_BCRYPT_ROUNDS} and {MAX_BCRYPT_ROUNDS}, "
                f"got {self._bcrypt_rounds}."
            )
        self._max_workers = max(1, int(self._cfg.max_concurrency))
        self._executor: ThreadPoolExecutor | None = None
        self._argon2: PasswordHasher | None = None
        self._dummy_hash: str | None = None
        self._closed = False

    @property
    def driver(self) -> str:
        return self._driver

    @property
    def max_concurrency(self) -> int:
        return self._max_workers

    def _get_executor(self) -> ThreadPoolExecutor:
        if self._closed:
            raise RuntimeError("Hasher has been closed.")
        if self._executor is None:
            self._executor = ThreadPoolExecutor(
                max_workers=self._max_workers,
                thread_name_prefix="karu-hash",
            )
        return self._executor

    def _argon2_hasher(self) -> PasswordHasher:
        if self._argon2 is None:
            self._argon2 = PasswordHasher(
                time_cost=self._cfg.time_cost,
                memory_cost=self._cfg.memory_cost,
                parallelism=self._cfg.parallelism,
                type=Type.ID,
            )
        return self._argon2

    async def _run[*Ts, T](self, fn: Callable[[*Ts], T], *args: *Ts) -> T:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._get_executor(), fn, *args)

    async def make(self, password: str) -> str:
        """Hash password using the configured driver inside the bounded executor."""
        pw_bytes = password.encode("utf-8")
        if len(pw_bytes) > MAX_PASSWORD_BYTES:
            raise ValueError(
                f"Password exceeds maximum length of {MAX_PASSWORD_BYTES} UTF-8 bytes."
            )
        if self._driver == "argon2id":
            return await self._run(self._argon2_hasher().hash, password)
        if len(pw_bytes) > MAX_BCRYPT_BYTES:
            raise ValueError(f"bcrypt passwords cannot exceed {MAX_BCRYPT_BYTES} UTF-8 bytes.")
        return await self._run(_hash_bcrypt, pw_bytes, self._bcrypt_rounds)

    async def check(self, password: str, hashed: str | None) -> bool:
        """Verify password against an Argon2id or bcrypt hash (auto-detected by prefix).

        A password or hash that can't match, such as the missing hash of an account that only
        uses social login, still costs one dummy check. Otherwise the response time would tell
        a caller that the account exists.
        """
        pw_bytes = password.encode("utf-8")
        hashed = hashed or ""
        if hashed.startswith("$argon2") and len(pw_bytes) <= MAX_PASSWORD_BYTES:
            matches = await self._run(_verify_argon2, self._argon2_hasher(), hashed, password)
        elif hashed.startswith(_BCRYPT_PREFIXES) and len(pw_bytes) <= MAX_BCRYPT_BYTES:
            matches = await self._run(_verify_bcrypt, pw_bytes, hashed)
        else:
            matches = None
        if matches is None:
            await self.dummy_check()
        return bool(matches)

    def needs_rehash(self, hashed: str) -> bool:
        """Return True if hashed uses a different algorithm or outdated parameters."""
        if not hashed:
            return True
        if self._driver == "argon2id":
            if not hashed.startswith("$argon2id$"):
                return True
            try:
                return bool(self._argon2_hasher().check_needs_rehash(hashed))
            except (InvalidHashError, ValueError):
                return True
        if not hashed.startswith(_BCRYPT_PREFIXES):
            return True
        cost = _bcrypt_cost(hashed)
        return cost is None or cost != self._bcrypt_rounds

    async def dummy_check(self) -> None:
        """Perform a constant-work dummy verification to mitigate user-enumeration timing."""
        if self._dummy_hash is None:
            self._dummy_hash = await self.make(_DUMMY_PASSWORD)  # costs the same as a check
        else:
            await self.check(_DUMMY_PASSWORD, self._dummy_hash)

    def close(self) -> None:
        """Shut down the bounded ThreadPoolExecutor owned by this Hasher."""
        self._closed = True
        executor, self._executor = self._executor, None
        if executor is not None:
            executor.shutdown(wait=True, cancel_futures=True)
