"""SQL queue driver and schema helpers compatible with SQLite and PostgreSQL."""

from __future__ import annotations

import traceback
import uuid
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from karu._internal.protocols import Clock
from karu.db.connection import DB
from karu.db.dialect import validate_identifier
from karu.db.types import raw
from karu.queue._manager_helpers import envelope_to_row
from karu.queue.contracts import JobEnvelope, now_ts
from karu.schema.blueprint import Blueprint
from karu.schema.runner import Schema

__all__ = ["DatabaseDriver", "create_queue_tables"]


async def create_queue_tables(
    schema: Schema,
    *,
    jobs_table: str = "jobs",
    failed_table: str = "failed_jobs",
    batches_table: str = "job_batches",
) -> None:
    """Create jobs, failed_jobs, and job_batches tables (with partial ready index)."""
    jobs = validate_identifier(jobs_table)
    failed = validate_identifier(failed_table)
    batches = validate_identifier(batches_table)

    if not await schema.has_table(jobs):

        def _jobs_bp(bp: Blueprint) -> None:
            bp.id()
            bp.string("queue", 128)
            bp.text("payload")
            bp.integer("attempts").default(0)
            bp.float_("reserved_at").nullable()
            bp.float_("available_at")
            bp.float_("created_at")
            bp.index(
                ("queue", "available_at"),
                name=f"{jobs}_ready_idx",
                where="reserved_at IS NULL",
            )

        await schema.create(jobs, _jobs_bp)

    if not await schema.has_table(failed):

        def _failed_bp(bp: Blueprint) -> None:
            bp.id()
            bp.string("uuid", 64).unique()
            bp.string("connection", 64)
            bp.string("queue", 128)
            bp.text("payload")
            bp.text("exception")
            bp.float_("failed_at")

        await schema.create(failed, _failed_bp)

    if not await schema.has_table(batches):

        def _batches_bp(bp: Blueprint) -> None:
            bp.string("id", 64).primary()
            bp.string("name", 255)
            bp.integer("total_jobs")
            bp.integer("pending_jobs")
            bp.integer("failed_jobs")
            bp.text("failed_job_ids")
            bp.text("options")
            bp.float_("cancelled_at").nullable()
            bp.float_("created_at")
            bp.float_("finished_at").nullable()

        await schema.create(batches, _batches_bp)


def _row_to_envelope(row: dict[str, Any]) -> JobEnvelope:
    env = JobEnvelope.from_json(str(row["payload"]))
    return replace(env, attempts=int(row["attempts"]))


def _format_exc(exc: BaseException) -> str:
    return "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))


class DatabaseDriver:
    """Async SQL queue driver using SKIP LOCKED on Postgres and conditional update on SQLite."""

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
            return str(updated["id"]), _row_to_envelope(updated)

    async def _pop_sqlite(
        self, queues: Sequence[str], now: float, stale: float
    ) -> tuple[str, JobEnvelope] | None:
        in_sql, params = self._queue_in_params(queues)
        params["now"] = now
        params["stale"] = stale
        tbl = self._jobs_table
        for _ in range(8):
            async with self._db.transaction():
                select_sql = (
                    f"SELECT id, queue, payload, attempts, reserved_at, available_at, created_at "  # noqa: S608
                    f"FROM {tbl} WHERE queue IN ({in_sql}) "
                    f"AND ((reserved_at IS NULL AND available_at <= :now) "
                    f"OR reserved_at <= :stale) "
                    f"ORDER BY available_at ASC, id ASC LIMIT 1"
                )
                row = await self._db.select_first(select_sql, params, force_writer=True)
                if row is None:
                    return None
                job_id = int(row["id"])
                update_sql = (
                    f"UPDATE {tbl} SET reserved_at = :now, attempts = attempts + 1 "  # noqa: S608
                    f"WHERE id = :id AND (reserved_at IS NULL OR reserved_at <= :stale)"
                )
                res = await self._db.exec(update_sql, {"now": now, "id": job_id, "stale": stale})
                if res.rowcount == 1:
                    env = JobEnvelope.from_json(str(row["payload"]))
                    return str(job_id), replace(env, attempts=int(row["attempts"]) + 1)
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
        await self._db.table(self._jobs_table).where("id", int(receipt_id)).delete()

    async def release(self, receipt_id: str, envelope: JobEnvelope, delay: float = 0.0) -> None:
        now = now_ts(self._clock)
        available_at = now + max(0.0, float(delay))
        updated = replace(envelope, available_at=available_at)
        await (
            self._db.table(self._jobs_table)
            .where("id", int(receipt_id))
            .update(
                {
                    "payload": updated.to_json(),
                    "attempts": updated.attempts,
                    "reserved_at": None,
                    "available_at": available_at,
                }
            )
        )

    async def size(self, queue: str = "default") -> int:
        count = await self._db.table(self._jobs_table).where("queue", queue).count()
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
        fail_uuid = uuid.uuid4().hex
        now = now_ts(self._clock)
        async with self._db.transaction():
            await self._db.table(self._jobs_table).where("id", int(receipt_id)).delete()
            await self._db.table(self._failed_table).insert(
                {
                    "uuid": fail_uuid,
                    "connection": connection,
                    "queue": envelope.queue,
                    "payload": envelope.to_json(),
                    "exception": _format_exc(exc),
                    "failed_at": now,
                }
            )
        return fail_uuid

    async def failed_jobs(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = await (
            self._db.table(self._failed_table).order_by("id", "asc").get()
        )
        return rows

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
