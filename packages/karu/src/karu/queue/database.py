"""SQL queue driver and schema helpers compatible with SQLite and PostgreSQL."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from karu._internal.protocols import Clock
from karu.db.connection import DB
from karu.db.dialect import validate_identifier
from karu.db.types import raw
from karu.queue._db_schema import create_queue_tables, queue_migration
from karu.queue._manager_helpers import envelope_to_row
from karu.queue.contracts import (
    JobEnvelope,
    decode_reserved,
    failed_record,
    make_receipt,
    now_ts,
    split_receipt,
)

__all__ = ["DatabaseDriver", "create_queue_tables", "queue_migration"]


# In tables made before Karu 0.0.8, SQLite gives the ID of a deleted job to the next one, so
# ``created_at`` tells the two apart.
_HELD = "id = :id AND attempts = :held AND created_at = :created_at AND reserved_at IS NOT NULL"


class DatabaseDriver:
    """Async SQL queue driver using SKIP LOCKED on Postgres and atomic UPDATE on SQLite."""

    is_shared: bool = True

    def __init__(
        self,
        db: DB,
        *,
        retry_after: float = 90.0,
        jobs_table: str = "jobs",
        failed_table: str = "failed_jobs",
        clock: Clock | None = None,
    ) -> None:
        self._db = db
        self._retry_after = float(retry_after)
        self._jobs_table = validate_identifier(jobs_table)
        self._failed_table = validate_identifier(failed_table)
        self._clock = clock

    @property
    def retry_after(self) -> float:
        """Seconds until a reservation that isn't renewed lapses."""
        return self._retry_after

    async def push(self, envelope: JobEnvelope) -> str:
        stored, row = envelope_to_row(envelope, now_ts(self._clock))
        res = await self._db.table(self._jobs_table).insert(row, returning=("id",))
        if res.rows:
            return str(res.rows[0]["id"])
        return str(res.lastrowid) if res.lastrowid is not None else stored.id

    async def bulk(self, envelopes: Sequence[JobEnvelope]) -> list[str]:
        if not envelopes:
            return []
        now = now_ts(self._clock)
        pairs = [envelope_to_row(env, now) for env in envelopes]
        async with self._db.transaction():
            await self._db.table(self._jobs_table).insert_many([row for _, row in pairs])
        return [stored.id for stored, _ in pairs]

    @staticmethod
    def _reservation(receipt_id: str) -> dict[str, Any]:
        """Return the parameters of ``_HELD`` for a receipt."""
        job_id, attempts, created_at = split_receipt(receipt_id, 3, label="Database receipt_id")
        return {"id": int(job_id), "held": int(attempts), "created_at": float(created_at)}

    async def _reserve_postgres(
        self, queue: str, now: float, stale: float
    ) -> dict[str, Any] | None:
        """Reserve a job; the caller opens the transaction that holds the row lock."""
        tbl = self._jobs_table
        select_sql = (
            f"SELECT id FROM {tbl} "  # noqa: S608
            f"WHERE queue = :queue "
            f"AND ((reserved_at IS NULL AND available_at <= :now) OR reserved_at <= :stale) "
            f"ORDER BY available_at ASC, id ASC LIMIT 1 FOR UPDATE SKIP LOCKED"
        )
        candidate = await self._db.select_first(
            select_sql, {"queue": queue, "now": now, "stale": stale}, force_writer=True
        )
        if candidate is None:
            return None
        update_sql = (
            f"UPDATE {tbl} "  # noqa: S608
            f"SET reserved_at = :now, attempts = attempts + 1 "
            f"WHERE id = :id RETURNING id, queue, payload, attempts, created_at"
        )
        return await self._db.select_first(
            update_sql, {"now": now, "id": int(candidate["id"])}, force_writer=True
        )

    async def _reserve_sqlite(self, queue: str, now: float, stale: float) -> dict[str, Any] | None:
        tbl = self._jobs_table
        update_sql = (
            f"UPDATE {tbl} SET reserved_at = :now, attempts = attempts + 1 "  # noqa: S608
            f"WHERE id = ("
            f"SELECT id FROM {tbl} WHERE queue = :queue "
            f"AND ((reserved_at IS NULL AND available_at <= :now) OR reserved_at <= :stale) "
            f"ORDER BY available_at ASC, id ASC LIMIT 1"
            f") AND (reserved_at IS NULL OR reserved_at <= :stale) "
            f"RETURNING id, queue, payload, attempts, created_at"
        )
        for attempt in range(8):
            try:
                res = await self._db.exec(update_sql, {"queue": queue, "now": now, "stale": stale})
            except Exception as exc:
                msg = str(exc).lower()
                if attempt == 7 or not ("locked" in msg or "busy" in msg):
                    raise
                await asyncio.sleep(0.005 * (attempt + 1))
                continue
            return res.rows[0] if res.rows else None
        return None

    async def pop(self, queues: Sequence[str]) -> tuple[str, JobEnvelope] | None:
        now = now_ts(self._clock)
        stale = now - self._retry_after
        row: dict[str, Any] | None = None
        # One query for each queue, so that an earlier queue always goes first.
        if self._db.dialect.name == "postgresql":
            async with self._db.transaction():
                for queue in queues:
                    if (row := await self._reserve_postgres(queue, now, stale)) is not None:
                        break
        else:
            for queue in queues:
                if (row := await self._reserve_sqlite(queue, now, stale)) is not None:
                    break
        if row is None:
            return None
        attempts = int(row["attempts"])
        envelope = decode_reserved(
            str(row["payload"]), job_id=str(row["id"]), queue=str(row["queue"]), attempts=attempts
        )
        return make_receipt(row["id"], attempts, repr(float(row["created_at"]))), envelope

    async def renew(self, receipt_id: str) -> bool:
        held = self._reservation(receipt_id)
        sql = (
            f"UPDATE {self._jobs_table} SET reserved_at = :now "  # noqa: S608
            f"WHERE {_HELD}"
        )
        res = await self._db.exec(sql, {"now": now_ts(self._clock), **held})
        return res.rowcount == 1

    async def ack(self, receipt_id: str) -> bool:
        held = self._reservation(receipt_id)
        sql = (
            f"DELETE FROM {self._jobs_table} "  # noqa: S608
            f"WHERE {_HELD}"
        )
        res = await self._db.exec(sql, held)
        return res.rowcount == 1

    async def release(self, receipt_id: str, envelope: JobEnvelope, delay: float = 0.0) -> bool:
        held = self._reservation(receipt_id)
        now = now_ts(self._clock)
        available_at = now + max(0.0, float(delay))
        updated = replace(envelope, available_at=available_at)
        sql = (
            f"UPDATE {self._jobs_table} "  # noqa: S608
            "SET payload = :payload, attempts = :attempts, reserved_at = NULL, "
            "available_at = :available_at "
            f"WHERE {_HELD}"
        )
        res = await self._db.exec(
            sql,
            {
                "payload": updated.to_json(),
                "attempts": updated.attempts,
                "available_at": available_at,
                **held,
            },
        )
        return res.rowcount == 1

    async def size(self, queue: str = "default") -> int:
        count = await self._db.table(self._jobs_table).where("queue", queue).count()
        return max(0, int(count))

    async def pending_count(self, queue: str = "default") -> int:
        count = (
            await self._db.table(self._jobs_table)
            .where("queue", queue)
            .where_null("reserved_at")
            .count()
        )
        return max(0, int(count))

    async def waiting_since(self) -> dict[str, float]:
        """Return since when each queue has a job that a worker could take. See ``Sizer``."""
        now = now_ts(self._clock)
        since = "CASE WHEN reserved_at IS NULL THEN available_at ELSE reserved_at + :hold END"
        rows = await self._db.select(
            f"SELECT queue, MIN({since}) AS since FROM {self._jobs_table} "  # noqa: S608
            "WHERE (reserved_at IS NULL AND available_at <= :now) OR reserved_at <= :stale "
            "GROUP BY queue",
            {"hold": self._retry_after, "now": now, "stale": now - self._retry_after},
            force_writer=True,
        )
        return {str(row["queue"]): float(row["since"]) for row in rows}

    async def clear(self, queue: str = "default") -> int:
        sql = (
            f"DELETE FROM {self._jobs_table} "  # noqa: S608
            "WHERE queue = :queue AND (reserved_at IS NULL OR reserved_at <= :stale)"
        )
        stale = now_ts(self._clock) - self._retry_after
        res = await self._db.exec(sql, {"queue": queue, "stale": stale})
        return max(0, int(res.rowcount))

    async def fail(
        self,
        receipt_id: str,
        envelope: JobEnvelope,
        exc: BaseException,
        *,
        connection: str = "database",
    ) -> str:
        record = failed_record(envelope, exc, connection=connection, failed_at=now_ts(self._clock))
        async with self._db.transaction():
            if not await self.ack(receipt_id):
                return ""
            await self._db.table(self._failed_table).insert(record)
        return str(record["uuid"])

    async def failed_jobs(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = await (
            self._db.table(self._failed_table).order_by("id", "asc").get()
        )
        return rows

    async def latest_failed(self, limit: int) -> list[dict[str, Any]]:
        """Return the newest failed jobs first, without reading the older ones."""
        rows: list[dict[str, Any]] = await (
            self._db.table(self._failed_table).order_by("id", "desc").limit(limit).get()
        )
        return rows

    async def failed_count(self) -> int:
        return max(0, int(await self._db.table(self._failed_table).count()))

    async def find_failed(self, fail_uuid: str) -> dict[str, Any] | None:
        row: dict[str, Any] | None = await (
            self._db.table(self._failed_table).where("uuid", fail_uuid).first()
        )
        return row

    async def forget_failed(self, fail_uuid: str) -> bool:
        deleted = await self._db.table(self._failed_table).where("uuid", fail_uuid).delete()
        return int(deleted) > 0

    async def flush_failed(self) -> int:
        deleted = await self._db.table(self._failed_table).where(raw("1 = 1")).delete()
        return max(0, int(deleted))
