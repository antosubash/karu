"""SQL database session store and separate sessions table schema helper."""

from __future__ import annotations

import time
from typing import Any

from karu._internal.json import decode_json, encode_json_str
from karu._internal.protocols import Clock
from karu.db.connection import DB
from karu.db.dialect import validate_identifier
from karu.db.errors import UniqueViolationError
from karu.schema.blueprint import Blueprint
from karu.schema.runner import Schema
from karu.session.session import is_valid_session_id

__all__ = ["DatabaseSessionStore", "create_sessions_table"]


def _now_ts(clock: Clock | None) -> float:
    return clock.now().timestamp() if clock is not None else time.time()


async def create_sessions_table(
    schema: Schema,
    *,
    table: str = "sessions",
) -> None:
    """Create the sessions table with indexed user_id and last_activity columns."""
    tbl = validate_identifier(table)
    if await schema.has_table(tbl):
        return

    def _sessions_bp(bp: Blueprint) -> None:
        bp.string("id", 128).primary()
        bp.big_integer("user_id").unsigned().nullable().index()
        bp.string("ip_address", 45).nullable()
        bp.text("user_agent").nullable()
        bp.text("payload")
        bp.float_("last_activity").index()
        bp.float_("expires_at").nullable().index()

    await schema.create(tbl, _sessions_bp)


class DatabaseSessionStore:
    """SQLite/PostgreSQL JSON session store supporting per-user session invalidation."""

    def __init__(
        self,
        db: DB,
        *,
        table: str = "sessions",
        clock: Clock | None = None,
    ) -> None:
        self._db = db
        self._table = validate_identifier(table)
        self._clock = clock

    async def read(self, session_id: str) -> dict[str, Any] | None:
        if not is_valid_session_id(session_id):
            return None
        row = (
            await self._db.table(self._table)
            .select("payload", "last_activity", "expires_at")
            .where("id", session_id)
            .use_writer()
            .first()
        )
        if row is None:
            return None
        now = _now_ts(self._clock)
        expires_at = row.get("expires_at")
        if isinstance(expires_at, (int, float)) and float(expires_at) <= now:
            await self.destroy(session_id)
            return None
        try:
            payload = decode_json(str(row["payload"]))
        except ValueError:
            await self.destroy(session_id)
            return None
        return dict(payload) if isinstance(payload, dict) else None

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
        if not is_valid_session_id(session_id):
            raise ValueError(f"Invalid session ID: {session_id!r}")
        ttl = max(0.0, float(lifetime))
        encoded = encode_json_str(data)
        now = _now_ts(self._clock)
        uid_val: int | None = None
        if isinstance(user_id, int) and not isinstance(user_id, bool):
            uid_val = user_id
        elif isinstance(user_id, str) and user_id.isdigit():
            uid_val = int(user_id)
        record = {
            "id": session_id,
            "user_id": uid_val,
            "ip_address": (ip_address or "")[:45] or None,
            "user_agent": user_agent or None,
            "payload": encoded,
            "last_activity": now,
            "expires_at": now + ttl,
        }
        updated = await self._db.table(self._table).where("id", session_id).update(record)
        if updated:
            return
        try:
            await self._db.table(self._table).insert(record)
        except UniqueViolationError:
            await self._db.table(self._table).where("id", session_id).update(record)

    async def destroy(self, session_id: str) -> bool:
        if not is_valid_session_id(session_id):
            return False
        deleted: int = await self._db.table(self._table).where("id", session_id).delete()
        return deleted > 0

    async def gc(self, *, lifetime: float | None = None) -> int:
        now = _now_ts(self._clock)
        if lifetime is None:
            deleted: int = (
                await self._db.table(self._table)
                .where_not_null("expires_at")
                .where("expires_at", "<=", now)
                .delete()
            )
            return deleted
        cutoff = now - max(0.0, float(lifetime))
        return await self._db.table(self._table).where("last_activity", "<=", cutoff).delete()

    async def invalidate_user_sessions(self, user_id: str | int) -> int:
        uid_val: int | str = user_id
        if isinstance(user_id, str) and user_id.isdigit():
            uid_val = int(user_id)
        deleted: int = await self._db.table(self._table).where("user_id", uid_val).delete()
        return deleted
