"""SQL queue driver and schema helpers compatible with SQLite and PostgreSQL."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from karu._internal.protocols import Clock
from karu.db.connection import DB
from karu.db.dialect import validate_identifier
from karu.db.types import raw
from karu.queue._db_schema import create_queue_tables
from karu.queue._manager_helpers import envelope_to_row
from karu.queue.contracts import (
    JobEnvelope,
    format_job_exception,
    make_receipt,
    now_ts,
    split_receipt,
)

__all__ = ["DatabaseDriver", "create_queue_tables"]


def _row_to_envelope(row: dict[str, Any]) -> JobEnvelope:
    env = JobEnvelope.from_json(str(row["payload"]))
    return replace(env, attempts=int(row["attempts"]))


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

    def _queue_in_params(self, queues: Sequence[str]) -> tuple[str, dict[str, Any]]:
        placeholders: list[str] = []
        params: dict[str, Any] = {}
        for idx, name in enumerate(queues):
            key = f"q_{idx}"
            placeholders.append(f":{key}")
            params[key] = name
        return ", ".join(placeholders), params

    @staticmethod
    def _split_receipt(receipt_id: str) -> tuple[int, int]:
        id_part, gen_part = split_receipt(receipt_id, 2, label="Database receipt_id")
        return int(id_part), int(gen_part)

    async def _pop_postgres(
        self, queues: Sequence[str], now: float, stale: float
    ) -> tuple[str, JobEnvelope] | None:
        in_sql, params = self._queue_in_params(queues)
        params["now"] = now
        params["stale"] = stale
        tbl = self._jobs_table
        async with self._db.transaction():
            select_sql = (
                f"SELECT id FROM {tbl} "  # noqa: S608
                f"WHERE queue IN ({in_sql}) "
                f"AND ((reserved_at IS NULL AND available_at <= :now) OR reserved_at <= :stale) "
                f"ORDER BY available_at ASC, id ASC LIMIT 1 FOR UPDATE SKIP LOCKED"
            )
            candidate = await self._db.select_first(select_sql, params, force_writer=True)
            if candidate is None:
                return None
            job_id = int(candidate["id"])
            update_sql = (
                f"UPDATE {tbl} "  # noqa: S608
                f"SET reserved_at = :now, attempts = attempts + 1 "
                f"WHERE id = :id RETURNING id, queue, payload, attempts, reserved_at, "
                f"available_at, created_at"
            )
            updated = await self._db.select_first(
                update_sql, {"now": now, "id": job_id}, force_writer=True
            )
            if updated is None:
                return None
            env = _row_to_envelope(updated)
            return make_receipt(int(updated["id"]), env.attempts), env

    async def _pop_sqlite(
        self, queues: Sequence[str], now: float, stale: float
    ) -> tuple[str, JobEnvelope] | None:
        in_sql, params = self._queue_in_params(queues)
        params["now"] = now
        params["stale"] = stale
        tbl = self._jobs_table
        update_sql = (
            f"UPDATE {tbl} SET reserved_at = :now, attempts = attempts + 1 "  # noqa: S608
            f"WHERE id = ("
            f"SELECT id FROM {tbl} WHERE queue IN ({in_sql}) "
            f"AND ((reserved_at IS NULL AND available_at <= :now) OR reserved_at <= :stale) "
            f"ORDER BY available_at ASC, id ASC LIMIT 1"
            f") AND (reserved_at IS NULL OR reserved_at <= :stale) "
            f"RETURNING id, queue, payload, attempts, reserved_at, available_at, created_at"
        )
        for attempt in range(8):
            try:
                res = await self._db.exec(update_sql, params)
            except Exception as exc:
                msg = str(exc).lower()
                if "locked" in msg or "busy" in msg:
                    if attempt == 7:
                        raise
                    await asyncio.sleep(0.005 * (attempt + 1))
                    continue
                raise
            if not res.rows:
                return None
            updated = res.rows[0]
            env = _row_to_envelope(updated)
            return make_receipt(int(updated["id"]), env.attempts), env
        return None

    async def pop(self, queues: Sequence[str]) -> tuple[str, JobEnvelope] | None:
        if not queues:
            return None
        now = now_ts(self._clock)
        stale = now - self._retry_after
        if self._db.dialect.name == "postgresql":
            return await self._pop_postgres(queues, now, stale)
        return await self._pop_sqlite(queues, now, stale)

    async def ack(self, receipt_id: str) -> None:
        job_id, expected = self._split_receipt(receipt_id)
        sql = (
            f"DELETE FROM {self._jobs_table} "  # noqa: S608
            "WHERE id = :id AND attempts = :attempts AND reserved_at IS NOT NULL"
        )
        await self._db.exec(sql, {"id": job_id, "attempts": expected})

    async def release(self, receipt_id: str, envelope: JobEnvelope, delay: float = 0.0) -> None:
        job_id, expected = self._split_receipt(receipt_id)
        now = now_ts(self._clock)
        available_at = now + max(0.0, float(delay))
        updated = replace(envelope, available_at=available_at)
        sql = (
            f"UPDATE {self._jobs_table} "  # noqa: S608
            "SET payload = :payload, attempts = :attempts, reserved_at = NULL, "
            "available_at = :available_at "
            "WHERE id = :id AND attempts = :expected AND reserved_at IS NOT NULL"
        )
        await self._db.exec(
            sql,
            {
                "payload": updated.to_json(),
                "attempts": updated.attempts,
                "available_at": available_at,
                "id": job_id,
                "expected": expected,
            },
        )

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

    async def clear(self, queue: str = "default") -> int:
        deleted = await self._db.table(self._jobs_table).where("queue", queue).delete()
        return max(0, int(deleted))

    async def fail(
        self,
        receipt_id: str,
        envelope: JobEnvelope,
        exc: BaseException,
        *,
        connection: str = "database",
    ) -> str:
        job_id, expected = self._split_receipt(receipt_id)
        fail_uuid = uuid.uuid4().hex
        now = now_ts(self._clock)
        del_sql = (
            f"DELETE FROM {self._jobs_table} "  # noqa: S608
            "WHERE id = :id AND attempts = :attempts AND reserved_at IS NOT NULL"
        )
        async with self._db.transaction():
            res = await self._db.exec(del_sql, {"id": job_id, "attempts": expected})
            if res.rowcount != 1:
                return ""
            await self._db.table(self._failed_table).insert(
                {
                    "uuid": fail_uuid,
                    "connection": connection,
                    "queue": envelope.queue,
                    "payload": envelope.to_json(),
                    "exception": format_job_exception(exc),
                    "failed_at": now,
                }
            )
        return fail_uuid

    async def failed_jobs(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = await (
            self._db.table(self._failed_table).order_by("id", "asc").get()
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
