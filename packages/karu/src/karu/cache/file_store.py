"""Filesystem cache store using SHA-256 filenames, atomic replaces, and O_NOFOLLOW."""

from __future__ import annotations

import contextlib
import hashlib
import os
from collections.abc import Generator
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

from karu._internal.fs import atomic_write, read_nofollow
from karu._internal.json import decode_json, encode_json
from karu._internal.protocols import Clock
from karu.cache.store import (
    BaseEnvelopeStore,
    Envelope,
    decode_envelope,
    encode_envelope,
    make_envelope,
    next_numeric,
    resolve_ttl_expiry,
    values_equal,
)

__all__ = ["FileStore"]

_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


def _sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


@contextlib.contextmanager
def _flock(path: Path) -> Generator[None]:
    if fcntl is None:  # pragma: no cover - non-POSIX platforms rely on the in-process lock
        yield
        return
    with path.open("ab") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


class FileStore(BaseEnvelopeStore):
    """Filesystem cache store using SHA-256 filenames, atomic replaces, and O_NOFOLLOW."""

    def __init__(self, root_dir: str | Path, *, clock: Clock | None = None) -> None:
        self._root = Path(root_dir)
        self._root.mkdir(parents=True, exist_ok=True)
        self._clock = clock

    def _path(self, key: str) -> Path:
        return self._root / f"{_sha256_hex(key)}.json"

    def _lock_path(self, name: str) -> Path:
        return self._root / f"lock_{_sha256_hex(name)}.lock"

    async def get_envelope(self, key: str) -> Envelope | None:
        path = self._path(key)
        raw = read_nofollow(path)
        if raw is None:
            return None
        try:
            env = decode_envelope(raw)
        except ValueError:
            path.unlink(missing_ok=True)
            return None
        if env.is_expired(self._now()):
            path.unlink(missing_ok=True)
            return None
        return env

    async def put_envelope(self, key: str, envelope: Envelope, ttl: float | None = None) -> bool:
        if ttl is not None and envelope.expires_at is None and envelope.stale_at is None:
            envelope = Envelope(
                value=envelope.value, expires_at=resolve_ttl_expiry(ttl, self._now())
            )
        atomic_write(self._root, self._path(key), encode_envelope(envelope))
        return True

    async def add(self, key: str, value: Any, ttl: float | None = None) -> bool:
        if await self.get_envelope(key) is not None:
            return False
        data = encode_envelope(make_envelope(value, ttl, self._now()))
        try:
            fd = os.open(self._path(key), os.O_CREAT | os.O_EXCL | os.O_WRONLY | _O_NOFOLLOW, 0o600)
        except FileExistsError:
            return False
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        return True

    async def compare_and_swap(
        self, key: str, expected: Any, new_value: Any, ttl: float | None = None
    ) -> bool:
        with _flock(self._root / ".cas.lock"):
            env = await self.get_envelope(key)
            if not values_equal(None if env is None else env.value, expected):
                return False
            return await self.put(key, new_value, ttl)

    async def touch(self, key: str, ttl: float | None) -> bool:
        env = await self.get_envelope(key)
        return False if env is None else await self.put(key, env.value, ttl)

    async def increment(self, key: str, amount: int | float = 1) -> int | float:
        env = await self.get_envelope(key)
        val = next_numeric(None if env is None else env.value, amount)
        new_env = Envelope(
            val,
            None if env is None else env.expires_at,
            None if env is None else env.stale_at,
        )
        atomic_write(self._root, self._path(key), encode_envelope(new_env))
        return val

    def _window_guard(self) -> AbstractContextManager[None]:
        return _flock(self._root / ".window.lock")

    async def forget(self, key: str) -> bool:
        path = self._path(key)
        existed = path.exists() or path.is_symlink()
        path.unlink(missing_ok=True)
        return existed

    async def flush(self) -> int:
        removed = 0
        for path in self._root.glob("*.json"):
            if not path.is_symlink():
                path.unlink(missing_ok=True)
                removed += 1
        return removed

    async def prune(self) -> int:
        now, removed = self._now(), 0
        for path in self._root.glob("*.json"):
            raw = read_nofollow(path)
            if raw is None:
                continue
            try:
                expired = decode_envelope(raw).is_expired(now)
            except ValueError:
                expired = True
            if expired:
                path.unlink(missing_ok=True)
                removed += 1
        for path in self._root.glob("lock_*.lock"):
            raw = read_nofollow(path)
            if raw is not None and self._lock_expired(raw, now):
                path.unlink(missing_ok=True)
                removed += 1
        return removed

    @staticmethod
    def _lock_expired(raw: bytes, now: float) -> bool:
        try:
            payload = decode_json(raw)
        except ValueError:
            return True
        return not isinstance(payload, dict) or float(payload.get("e", 0.0)) <= now

    async def acquire_lock(self, name: str, owner: str, ttl_seconds: float) -> bool:
        path, now = self._lock_path(name), self._now()
        data = encode_json({"o": owner, "e": now + max(0.0, float(ttl_seconds))})
        for _ in range(2):
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | _O_NOFOLLOW, 0o600)
            except FileExistsError:
                raw = read_nofollow(path)
                if raw is None or self._lock_expired(raw, now):
                    path.unlink(missing_ok=True)
                    continue
                return False
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            return True
        return False

    async def release_lock(self, name: str, owner: str) -> bool:
        path = self._lock_path(name)
        raw = read_nofollow(path)
        if raw is None:
            return False
        try:
            payload = decode_json(raw)
        except ValueError:
            return False
        if not isinstance(payload, dict) or payload.get("o") != owner:
            return False
        path.unlink(missing_ok=True)
        return True

    async def force_release_lock(self, name: str) -> None:
        self._lock_path(name).unlink(missing_ok=True)
