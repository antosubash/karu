"""SQL database session store and separate sessions table schema helper."""

from __future__ import annotations

from typing import Any

from karu._internal.clock import clock_timestamp
from karu._internal.json import decode_json, encode_json_str
from karu._internal.protocols import Clock
from karu.db.connection import DB
from karu.db.dialect import validate_identifier
from karu.db.tx_context import without_sticky
from karu.schema.blueprint import Blueprint
from karu.schema.runner import Schema
from karu.session.session import is_valid_session_id, user_index_key

__all__ = ["DatabaseSessionStore", "create_sessions_table"]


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
        bp.string("user_id", 128).nullable().index()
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
        now = clock_timestamp(self._clock)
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
        existing: bool = False,
        user_id: str | int | None = None,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> bool:
        if not is_valid_session_id(session_id):
            raise ValueError(f"Invalid session ID: {session_id!r}")
        ttl = max(0.0, float(lifetime))
        encoded = encode_json_str(data)
        now = clock_timestamp(self._clock)
        updates = {
            "user_id": user_index_key(user_id),
            "ip_address": (ip_address or "")[:45] or None,
            "user_agent": user_agent or None,
            "payload": encoded,
            "last_activity": now,
            "expires_at": now + ttl,
        }
        with without_sticky():  # sessions are read from the primary anyway
            rows = self._db.table(self._table)
            if existing:
                updated: int = await rows.where("id", session_id).update(updates)
                return updated > 0
            await rows.upsert(
                [{"id": session_id, **updates}],
                conflict_cols=["id"],
                update_cols=list(updates),
            )
        return True

    async def destroy(self, session_id: str) -> bool:
        if not is_valid_session_id(session_id):
            return False
        with without_sticky():
            deleted: int = await self._db.table(self._table).where("id", session_id).delete()
        return deleted > 0

    async def gc(self, *, lifetime: float | None = None) -> int:
        now = clock_timestamp(self._clock)
        expired = self._db.table(self._table).where("expires_at", "<=", now)
        if lifetime is not None:
            cutoff = now - max(0.0, float(lifetime))
            expired = self._db.table(self._table).where("last_activity", "<=", cutoff)
        with without_sticky():
            deleted: int = await expired.delete()
        return deleted

    async def invalidate_user_sessions(self, user_id: str | int) -> int:
        deleted: int = await self._db.table(self._table).where("user_id", str(user_id)).delete()
        return deleted
