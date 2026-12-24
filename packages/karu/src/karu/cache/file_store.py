"""Filesystem cache store using SHA-256 filenames, atomic replaces, and O_NOFOLLOW."""

from __future__ import annotations

import contextlib
import hashlib
import math
import os
import sys
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager
from pathlib import Path

if sys.platform == "win32":  # pragma: no cover
    import msvcrt
else:
    import fcntl

from karu._internal.fs import atomic_write, read_nofollow
from karu._internal.json import decode_json, encode_json
from karu._internal.protocols import Clock
from karu.cache.store import (
    DROP,
    BaseEnvelopeStore,
    Envelope,
    EnvelopeChange,
    encode_envelope,
    live_envelope,
    with_ttl,
)

__all__ = ["FileStore"]


def _sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _live_lock_owner(raw: bytes | None, now: float) -> str | None:
    """Return who holds a lock file, or ``None`` if it is missing, unreadable or expired."""
    try:
        payload = None if raw is None else decode_json(raw)
        if not isinstance(payload, dict) or float(payload["e"]) <= now:
            return None
        return str(payload["o"])
    except (KeyError, TypeError, ValueError):
        return None


@contextlib.contextmanager
def _flock(path: Path) -> Generator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)  # it may have been deleted while the app runs
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    except PermissionError:  # another user, such as root, made the file: reading is enough
        fd = os.open(path, os.O_RDONLY)
    try:
        if sys.platform == "win32":  # pragma: no cover
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
    finally:
        os.close(fd)  # also releases the flock


class FileStore(BaseEnvelopeStore):
    """Filesystem cache store using SHA-256 filenames, atomic replaces, and O_NOFOLLOW.

    Several processes on one host can share the directory: every change holds one ``flock``.
    """

    def __init__(self, root_dir: str | Path, *, clock: Clock | None = None) -> None:
        self._root = Path(root_dir)
        self._root.mkdir(parents=True, exist_ok=True)
        self._clock = clock

    def _path(self, key: str) -> Path:
        return self._root / f"{_sha256_hex(key)}.json"

    def _lock_path(self, name: str) -> Path:
        return self._root / f"lock_{_sha256_hex(name)}.lock"

    def _guard(self) -> AbstractContextManager[None]:
        """Exclude other processes from a read-then-write. Hold it only in code without awaits."""
        return _flock(self._root / ".lock")

    def _read(self, key: str) -> Envelope | None:
        return live_envelope(read_nofollow(self._path(key)), self._now())

    def _write(self, key: str, envelope: Envelope) -> None:
        atomic_write(self._root, self._path(key), encode_envelope(envelope))

    def _remove_if(self, path: Path, condition: Callable[[bytes], bool]) -> bool:
        """Delete ``path`` if its current content meets ``condition``."""
        with self._guard():
            raw = read_nofollow(path)
            if raw is None or not condition(raw):
                return False
            path.unlink(missing_ok=True)
            return True

    def _unlink(self, path: Path) -> bool:
        with self._guard():
            try:
                path.unlink()
            except FileNotFoundError:
                return False
            return True

    async def get_envelope(self, key: str) -> Envelope | None:
        return self._read(key)

    async def put_envelope(self, key: str, envelope: Envelope, ttl: float | None = None) -> bool:
        envelope = with_ttl(envelope, ttl, self._now())
        with self._guard():
            self._write(key, envelope)
        return True

    async def update_envelope(self, key: str, change: EnvelopeChange) -> bool:
        with self._guard():
            new = change(self._read(key))
            if new is None:
                return False
            if new is DROP:
                self._path(key).unlink(missing_ok=True)
            else:
                self._write(key, new)
            return True

    async def forget(self, key: str) -> bool:
        return self._unlink(self._path(key))

    async def flush(self) -> int:
        return sum(self._unlink(path) for path in self._root.glob("*.json"))

    async def prune(self) -> int:
        now = self._now()
        removed = 0
        for pattern, is_dead in (
            ("*.json", lambda raw: live_envelope(raw, now) is None),
            ("lock_*.lock", lambda raw: _live_lock_owner(raw, now) is None),
        ):
            for path in self._root.glob(pattern):
                raw = read_nofollow(path)
                # Look first without the guard, so live entries don't hold up other processes.
                if raw is not None and is_dead(raw):
                    removed += self._remove_if(path, is_dead)
        return removed

    async def acquire_lock(self, name: str, owner: str, ttl_seconds: float) -> bool:
        path, now = self._lock_path(name), self._now()
        data = encode_json({"o": owner, "e": now + max(0.0, float(ttl_seconds))})
        with self._guard():
            if _live_lock_owner(read_nofollow(path), now) is not None:
                return False
            atomic_write(self._root, path, data)
            return True

    async def release_lock(self, name: str, owner: str) -> bool:
        return self._remove_if(
            self._lock_path(name), lambda raw: _live_lock_owner(raw, -math.inf) == owner
        )

    async def force_release_lock(self, name: str) -> None:
        self._unlink(self._lock_path(name))
