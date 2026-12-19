"""JSON-only session stores: Memory, File (O_NOFOLLOW + atomic replace), and Cookie (4KB cap)."""

from __future__ import annotations

import errno
import os
import tempfile
import time
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from karu._internal.json import decode_json, encode_json
from karu._internal.protocols import Clock
from karu.session._cookie_store import MAX_COOKIE_HEADER_BYTES, CookieSessionStore
from karu.session.session import is_valid_session_id

__all__ = [
    "MAX_COOKIE_HEADER_BYTES",
    "CookieSessionStore",
    "FileSessionStore",
    "MemorySessionStore",
    "SessionStore",
]

_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


def _now_ts(clock: Clock | None) -> float:
    return clock.now().timestamp() if clock is not None else time.time()


def _json_roundtrip(data: dict[str, Any]) -> dict[str, Any]:
    decoded = decode_json(encode_json(data))
    if not isinstance(decoded, dict):
        raise TypeError("Session data must serialize to a JSON object.")
    return decoded


def _atomic_write(directory: Path, target: Path, data: bytes) -> None:
    fd, tmp_name = tempfile.mkstemp(dir=directory, prefix=".sess_", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        tmp_path.replace(target)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _read_nofollow(path: Path) -> bytes | None:
    try:
        fd = os.open(path, os.O_RDONLY | _O_NOFOLLOW)
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ELOOP, errno.EISDIR):
            return None
        raise
    with os.fdopen(fd, "rb") as handle:
        return handle.read()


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
        user_id: str | int | None = None,
    ) -> None: ...

    async def destroy(self, session_id: str) -> bool: ...

    async def gc(self) -> int: ...


class MemorySessionStore:
    """In-memory JSON-only session store enforcing expiration and user invalidation."""

    def __init__(self, *, clock: Clock | None = None) -> None:
        self._clock = clock
        self._entries: dict[str, tuple[bytes, float, str | int | None]] = {}

    async def read(self, session_id: str) -> dict[str, Any] | None:
        if not is_valid_session_id(session_id):
            return None
        entry = self._entries.get(session_id)
        if entry is None:
            return None
        raw, expires_at, _user_id = entry
        if expires_at <= _now_ts(self._clock):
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
        user_id: str | int | None = None,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> None:
        del ip_address, user_agent
        if not is_valid_session_id(session_id):
            raise ValueError(f"Invalid session ID: {session_id!r}")
        raw = encode_json(data)
        expires_at = _now_ts(self._clock) + max(0.0, float(lifetime))
        self._entries[session_id] = (raw, expires_at, user_id)

    async def destroy(self, session_id: str) -> bool:
        return self._entries.pop(session_id, None) is not None

    async def gc(self) -> int:
        now = _now_ts(self._clock)
        expired = [sid for sid, (_raw, exp, _uid) in self._entries.items() if exp <= now]
        for sid in expired:
            self._entries.pop(sid, None)
        return len(expired)

    async def invalidate_user_sessions(self, user_id: str | int) -> int:
        targets = [sid for sid, (_raw, _exp, uid) in self._entries.items() if uid == user_id]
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
        path = self._path(session_id)
        raw = _read_nofollow(path)
        if raw is None:
            return None
        try:
            payload = decode_json(raw)
        except ValueError:
            path.unlink(missing_ok=True)
            return None
        if not isinstance(payload, dict) or not isinstance(payload.get("d"), dict):
            path.unlink(missing_ok=True)
            return None
        expires_at = payload.get("e")
        if isinstance(expires_at, (int, float)) and float(expires_at) <= _now_ts(self._clock):
            path.unlink(missing_ok=True)
            return None
        return dict(payload["d"])

    async def write(
        self,
        session_id: str,
        data: dict[str, Any],
        lifetime: float,
        *,
        user_id: str | int | None = None,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> None:
        path = self._path(session_id)
        envelope = {
            "d": _json_roundtrip(data),
            "e": _now_ts(self._clock) + max(0.0, float(lifetime)),
            "u": user_id,
            "ip": ip_address,
            "ua": user_agent,
        }
        _atomic_write(self._root, path, encode_json(envelope))

    async def destroy(self, session_id: str) -> bool:
        if not is_valid_session_id(session_id):
            return False
        path = self._path(session_id)
        if not path.exists():
            return False
        path.unlink(missing_ok=True)
        return True

    async def gc(self) -> int:
        now = _now_ts(self._clock)
        removed = 0
        for path in list(self._root.glob("*.json")):
            raw = _read_nofollow(path)
            if raw is None:
                continue
            try:
                payload = decode_json(raw)
                exp = payload.get("e") if isinstance(payload, dict) else None
            except ValueError:
                path.unlink(missing_ok=True)
                removed += 1
                continue
            if not isinstance(exp, (int, float)) or float(exp) <= now:
                path.unlink(missing_ok=True)
                removed += 1
        return removed

    async def invalidate_user_sessions(self, user_id: str | int) -> int:
        removed = 0
        for path in list(self._root.glob("*.json")):
            raw = _read_nofollow(path)
            if raw is None:
                continue
            try:
                payload = decode_json(raw)
            except ValueError:
                continue
            if isinstance(payload, dict) and payload.get("u") == user_id:
                path.unlink(missing_ok=True)
                removed += 1
        return removed
