"""JSON-only session stores: Memory, File (O_NOFOLLOW + atomic replace), and Cookie (4KB cap)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from karu._internal.clock import clock_timestamp
from karu._internal.fs import atomic_write, file_lock, read_nofollow
from karu._internal.json import decode_json, encode_json
from karu._internal.protocols import Clock
from karu.session._cookie_store import MAX_COOKIE_HEADER_BYTES, CookieSessionStore
from karu.session.session import is_valid_session_id, user_index_key

__all__ = [
    "MAX_COOKIE_HEADER_BYTES",
    "CookieSessionStore",
    "FileSessionStore",
    "MemorySessionStore",
    "SessionStore",
]


@runtime_checkable
class SessionStore(Protocol):
    """Contract implemented by all JSON-only Karu session backends."""

    async def read(self, session_id: str) -> dict[str, Any] | None: ...

    async def write(
        self,
        session_id: str,
        data: dict[str, Any],
        lifetime: float,
        *,
        existing: bool = False,
        user_id: str | int | None = None,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> bool:
        """Store ``data`` and return True.

        With ``existing=True`` the session was loaded earlier in the request: if another request
        has destroyed it since (a logout, say), store nothing and return False.
        """
        ...

    async def destroy(self, session_id: str) -> bool: ...

    async def gc(self) -> int: ...


class MemorySessionStore:
    """In-memory JSON-only session store enforcing expiration and user invalidation."""

    def __init__(self, *, clock: Clock | None = None) -> None:
        self._clock = clock
        self._entries: dict[str, tuple[bytes, float, str | None]] = {}

    async def read(self, session_id: str) -> dict[str, Any] | None:
        if not is_valid_session_id(session_id):
            return None
        entry = self._entries.get(session_id)
        if entry is None:
            return None
        raw, expires_at, _user_id = entry
        if expires_at <= clock_timestamp(self._clock):
            self._entries.pop(session_id, None)
            return None
        decoded = decode_json(raw)
        return dict(decoded) if isinstance(decoded, dict) else None

    async def write(
        self,
        session_id: str,
        data: dict[str, Any],
        lifetime: float,
        *,
        existing: bool = False,
        user_id: str | int | None = None,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> bool:
        del ip_address, user_agent
        if not is_valid_session_id(session_id):
            raise ValueError(f"Invalid session ID: {session_id!r}")
        if existing and session_id not in self._entries:
            return False
        raw = encode_json(data)
        expires_at = clock_timestamp(self._clock) + max(0.0, float(lifetime))
        self._entries[session_id] = (raw, expires_at, user_index_key(user_id))
        return True

    async def destroy(self, session_id: str) -> bool:
        return self._entries.pop(session_id, None) is not None

    async def gc(self) -> int:
        now = clock_timestamp(self._clock)
        expired = [sid for sid, (_raw, exp, _uid) in self._entries.items() if exp <= now]
        for sid in expired:
            self._entries.pop(sid, None)
        return len(expired)

    async def invalidate_user_sessions(self, user_id: str | int) -> int:
        targets = [sid for sid, (_raw, _exp, uid) in self._entries.items() if uid == str(user_id)]
        for sid in targets:
            self._entries.pop(sid, None)
        return len(targets)


class FileSessionStore:
    """Filesystem JSON session store with strict ID validation, atomic replaces, and O_NOFOLLOW."""

    def __init__(self, root_dir: str | Path, *, clock: Clock | None = None) -> None:
        self._root = Path(root_dir)
        self._root.mkdir(parents=True, exist_ok=True)
        self._clock = clock

    def _path(self, session_id: str) -> Path:
        if not is_valid_session_id(session_id):
            raise ValueError(f"Invalid session ID: {session_id!r}")
        return self._root / f"{session_id}.json"

    async def read(self, session_id: str) -> dict[str, Any] | None:
        if not is_valid_session_id(session_id):
            return None
        return await asyncio.to_thread(self._read, self._path(session_id))

    def _read(self, path: Path) -> dict[str, Any] | None:
        raw = read_nofollow(path)
        if raw is None:
            return None
        envelope = self._live_envelope(raw)
        if envelope is None:
            self._remove_if(path, lambda current: current is None)
            return None
        return envelope["d"]

    def _live_envelope(self, raw: bytes) -> dict[str, Any] | None:
        """Decode a session file, or return None if it is damaged or expired."""
        try:
            payload = decode_json(raw)
        except ValueError:
            return None
        if not isinstance(payload, dict) or not isinstance(payload.get("d"), dict):
            return None
        expires_at = payload.get("e")
        if not isinstance(expires_at, int | float) or expires_at <= clock_timestamp(self._clock):
            return None
        return payload

    async def write(
        self,
        session_id: str,
        data: dict[str, Any],
        lifetime: float,
        *,
        existing: bool = False,
        user_id: str | int | None = None,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> bool:
        envelope = {
            "d": data,
            "e": clock_timestamp(self._clock) + max(0.0, float(lifetime)),
            "u": user_index_key(user_id),
            "ip": ip_address,
            "ua": user_agent,
        }
        path, encoded = self._path(session_id), encode_json(envelope)
        return await asyncio.to_thread(self._write, path, encoded, existing)

    def _write(self, path: Path, encoded: bytes, existing: bool) -> bool:
        with self._guard(path):
            if existing and not path.exists():
                return False
            atomic_write(self._root, path, encoded, prefix=".sess_", suffix=".tmp")
        return True

    def _guard(self, path: Path) -> AbstractContextManager[None]:
        """Keep other requests from changing the file between a check and what depends on it.

        One lock for each first character of the ids, so that few requests wait for another.
        """
        return file_lock(self._root / f".lock_{path.name[0]}")

    async def destroy(self, session_id: str) -> bool:
        if not is_valid_session_id(session_id):
            return False
        return await asyncio.to_thread(self._unlink, self._path(session_id))

    def _unlink(self, path: Path) -> bool:
        with self._guard(path):
            try:
                path.unlink()
            except FileNotFoundError:
                return False
        return True

    async def gc(self) -> int:
        return await asyncio.to_thread(self._remove_where, lambda envelope: envelope is None)

    async def invalidate_user_sessions(self, user_id: str | int) -> int:
        owner = str(user_id)
        return await asyncio.to_thread(
            self._remove_where, lambda envelope: envelope is not None and envelope.get("u") == owner
        )

    def _remove_where(self, matches: Callable[[dict[str, Any] | None], bool]) -> int:
        """Delete the session files whose live envelope (None if damaged or expired) matches."""
        return sum(self._remove_if(path, matches) for path in list(self._root.glob("*.json")))

    def _remove_if(self, path: Path, matches: Callable[[dict[str, Any] | None], bool]) -> bool:
        with self._guard(path):  # another request can renew the session until the lock is held
            raw = read_nofollow(path)
            if raw is None or not matches(self._live_envelope(raw)):
                return False
            path.unlink(missing_ok=True)
            return True
