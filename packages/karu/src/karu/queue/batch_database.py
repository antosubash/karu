"""SQL-backed DatabaseBatchStore using the job_batches table (multi-process safe)."""

from __future__ import annotations

import uuid
from typing import Any

from karu._internal.json import decode_json, encode_json_str
from karu._internal.protocols import Clock
from karu.db.connection import DB
from karu.db.dialect import validate_identifier
from karu.queue.chains import Batch, BatchOutcome
from karu.queue.contracts import now_ts

__all__ = ["DatabaseBatchStore"]


class DatabaseBatchStore:
    """SQL-backed BatchRepository using the job_batches table.

    Callbacks live in the JSON ``options`` column (see ``karu.queue.callbacks``), so any
    worker process can run them. Every counter update is *write-first* inside a
    transaction (the ``UPDATE`` takes the row/database write lock before anything is
    read, which avoids SQLite's deferred-transaction upgrade deadlock), and the
    ``finished_at`` transition is claimed with ``... WHERE finished_at IS NULL`` so exactly
    one worker across all processes observes ``finished_now``.
    """

    def __init__(
        self,
        db: DB,
        *,
        batches_table: str = "job_batches",
        clock: Clock | None = None,
    ) -> None:
        self._db = db
        self._table = validate_identifier(batches_table)
        self._clock = clock

    @staticmethod
    def _from_row(row: dict[str, Any]) -> Batch:
        raw_failed = decode_json(str(row["failed_job_ids"]))
        raw_opts = row["options"]
        opts = raw_opts if isinstance(raw_opts, dict) else decode_json(str(raw_opts))
        return Batch(
            id=str(row["id"]),
            name=str(row["name"]),
            total_jobs=int(row["total_jobs"]),
            pending_jobs=int(row["pending_jobs"]),
            failed_jobs=int(row["failed_jobs"]),
            failed_job_ids=tuple(str(x) for x in raw_failed)
            if isinstance(raw_failed, list)
            else (),
            options=dict(opts) if isinstance(opts, dict) else {},
            cancelled_at=None if row["cancelled_at"] is None else float(row["cancelled_at"]),
            created_at=float(row["created_at"]),
            finished_at=None if row["finished_at"] is None else float(row["finished_at"]),
        )

    async def _read(self, batch_id: str) -> Batch | None:
        row: dict[str, Any] | None = (
            await self._db.table(self._table).where("id", batch_id).use_writer().first()
        )
        return self._from_row(row) if row is not None else None

    async def _claim_finish(self, batch: Batch) -> bool:
        """Atomically claim the finished transition; True for exactly one caller."""
        if batch.pending_jobs != 0 or batch.finished_at is not None:
            return False
        now = now_ts(self._clock)
        res = await self._db.exec(
            f"UPDATE {self._table} SET finished_at = :now "  # noqa: S608
            "WHERE id = :id AND pending_jobs = 0 AND finished_at IS NULL",
            {"now": now, "id": batch.id},
        )
        if res.rowcount == 1:
            batch.finished_at = now
            return True
        return False

    async def create(
        self,
        *,
        name: str,
        total_jobs: int,
        options: dict[str, Any] | None = None,
        batch_id: str | None = None,
    ) -> Batch:
        now = now_ts(self._clock)
        bid = batch_id or uuid.uuid4().hex
        opts = dict(options or {})
        finished_at = now if total_jobs == 0 else None
        await self._db.table(self._table).insert(
            {
                "id": bid,
                "name": name,
                "total_jobs": total_jobs,
                "pending_jobs": total_jobs,
                "failed_jobs": 0,
                "failed_job_ids": "[]",
                "options": encode_json_str(opts),
                "cancelled_at": None,
                "created_at": now,
                "finished_at": finished_at,
            }
        )
        return Batch(
            id=bid,
            name=name,
            total_jobs=total_jobs,
            pending_jobs=total_jobs,
            failed_jobs=0,
            options=opts,
            created_at=now,
            finished_at=finished_at,
        )

    async def find(self, batch_id: str) -> Batch | None:
        return await self._read(batch_id)

    async def record_success(self, batch_id: str) -> BatchOutcome | None:
        async with self._db.transaction():
            await self._db.exec(
                f"UPDATE {self._table} SET pending_jobs = pending_jobs - 1 "  # noqa: S608
                "WHERE id = :id AND pending_jobs > 0",
                {"id": batch_id},
            )
            batch = await self._read(batch_id)
            if batch is None:
                return None
            finished_now = await self._claim_finish(batch)
        return BatchOutcome(batch, finished_now=finished_now)

    async def record_failure(self, batch_id: str, job_id: str) -> BatchOutcome | None:
        async with self._db.transaction():
            res = await self._db.exec(
                f"UPDATE {self._table} SET failed_jobs = failed_jobs + 1, "  # noqa: S608
                "pending_jobs = CASE WHEN pending_jobs > 0 THEN pending_jobs - 1 ELSE 0 END "
                "WHERE id = :id",
                {"id": batch_id},
            )
            if res.rowcount == 0:
                return None
            batch = await self._read(batch_id)
            if batch is None:
                return None
            batch.failed_job_ids = (*batch.failed_job_ids, job_id)
            updates: dict[str, Any] = {
                "failed_job_ids": encode_json_str(list(batch.failed_job_ids))
            }
            if not batch.allows_failures() and batch.cancelled_at is None:
                batch.cancelled_at = now_ts(self._clock)
                updates["cancelled_at"] = batch.cancelled_at
            await self._db.table(self._table).where("id", batch_id).update(updates)
            finished_now = await self._claim_finish(batch)
        return BatchOutcome(batch, first_failure=batch.failed_jobs == 1, finished_now=finished_now)

    async def cancel(self, batch_id: str) -> Batch | None:
        await self._db.exec(
            f"UPDATE {self._table} SET cancelled_at = :now "  # noqa: S608
            "WHERE id = :id AND cancelled_at IS NULL",
            {"now": now_ts(self._clock), "id": batch_id},
        )
        return await self._read(batch_id)

    async def delete(self, batch_id: str) -> bool:
        deleted = await self._db.table(self._table).where("id", batch_id).delete()
        return int(deleted) > 0
