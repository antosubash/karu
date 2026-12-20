"""SQL-backed DatabaseBatchStore using the job_batches table."""

from __future__ import annotations

import uuid
from typing import Any

from karu._internal.json import decode_json, encode_json_str
from karu._internal.protocols import Clock
from karu.db.connection import DB
from karu.db.dialect import validate_identifier
from karu.queue.chains import Batch, BatchCallback, fire_batch_hooks
from karu.queue.contracts import now_ts

__all__ = ["DatabaseBatchStore"]


class DatabaseBatchStore:
    """SQL-backed BatchRepository using the job_batches table.

    Note: ``then_fn``, ``catch_fn``, and ``finally_fn`` callbacks are stored in an
    in-process map keyed by ``batch_id`` (JSON-only; never pickled) and fire only
    within the process that registered them.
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
        self._hooks: dict[
            str, tuple[BatchCallback | None, BatchCallback | None, BatchCallback | None]
        ] = {}

    @staticmethod
    def _from_row(row: dict[str, Any]) -> Batch:
        raw_failed = decode_json(str(row["failed_job_ids"]))
        raw_opts = decode_json(str(row["options"]))
        return Batch(
            id=str(row["id"]),
            name=str(row["name"]),
            total_jobs=int(row["total_jobs"]),
            pending_jobs=int(row["pending_jobs"]),
            failed_jobs=int(row["failed_jobs"]),
            failed_job_ids=tuple(str(x) for x in raw_failed)
            if isinstance(raw_failed, list)
            else (),
            options=dict(raw_opts) if isinstance(raw_opts, dict) else {},
            cancelled_at=None if row["cancelled_at"] is None else float(row["cancelled_at"]),
            created_at=float(row["created_at"]),
            finished_at=None if row["finished_at"] is None else float(row["finished_at"]),
        )

    async def _select_for_update(self, batch_id: str) -> dict[str, Any] | None:
        query = self._db.table(self._table).where("id", batch_id)
        if self._db.dialect.name == "postgresql":
            query = query.lock_for_update()
        else:
            query = query.use_writer()
        row: dict[str, Any] | None = await query.first()
        return row

    async def create(
        self,
        *,
        name: str,
        total_jobs: int,
        options: dict[str, Any] | None = None,
        batch_id: str | None = None,
        then_fn: BatchCallback | None = None,
        catch_fn: BatchCallback | None = None,
        finally_fn: BatchCallback | None = None,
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
        batch = Batch(
            id=bid,
            name=name,
            total_jobs=total_jobs,
            pending_jobs=total_jobs,
            failed_jobs=0,
            options=opts,
            created_at=now,
            finished_at=finished_at,
        )
        for cb_name, cb in (
            ("then_fn", then_fn),
            ("catch_fn", catch_fn),
            ("finally_fn", finally_fn),
        ):
            if cb is not None and not callable(cb):
                raise TypeError(f"Batch callback {cb_name} must be callable or None.")
        self._hooks[bid] = (then_fn, catch_fn, finally_fn)
        if batch.finished():
            await fire_batch_hooks(batch, hooks=self._hooks)
        return batch

    async def find(self, batch_id: str) -> Batch | None:
        row: dict[str, Any] | None = (
            await self._db.table(self._table).where("id", batch_id).use_writer().first()
        )
        return self._from_row(row) if row is not None else None

    async def record_success(self, batch_id: str) -> Batch | None:
        async with self._db.transaction():
            row = await self._select_for_update(batch_id)
            if row is None:
                return None
            batch = self._from_row(row)
            batch.pending_jobs = max(0, batch.pending_jobs - 1)
            if batch.pending_jobs == 0 and batch.finished_at is None:
                batch.finished_at = now_ts(self._clock)
            await (
                self._db.table(self._table)
                .where("id", batch_id)
                .update({"pending_jobs": batch.pending_jobs, "finished_at": batch.finished_at})
            )
        await fire_batch_hooks(batch, hooks=self._hooks)
        return batch

    async def record_failure(self, batch_id: str, job_id: str) -> Batch | None:
        async with self._db.transaction():
            row = await self._select_for_update(batch_id)
            if row is None:
                return None
            batch = self._from_row(row)
            first_failure = batch.failed_jobs == 0
            batch.failed_jobs += 1
            batch.pending_jobs = max(0, batch.pending_jobs - 1)
            batch.failed_job_ids = (*batch.failed_job_ids, job_id)
            now = now_ts(self._clock)
            if not batch.allows_failures() and batch.cancelled_at is None:
                batch.cancelled_at = now
            if batch.pending_jobs == 0 and batch.finished_at is None:
                batch.finished_at = now
            await (
                self._db.table(self._table)
                .where("id", batch_id)
                .update(
                    {
                        "pending_jobs": batch.pending_jobs,
                        "failed_jobs": batch.failed_jobs,
                        "failed_job_ids": encode_json_str(list(batch.failed_job_ids)),
                        "cancelled_at": batch.cancelled_at,
                        "finished_at": batch.finished_at,
                    }
                )
            )
        await fire_batch_hooks(batch, hooks=self._hooks, first_failure=first_failure)
        return batch

    async def cancel(self, batch_id: str) -> Batch | None:
        async with self._db.transaction():
            row = await self._select_for_update(batch_id)
            if row is None:
                return None
            batch = self._from_row(row)
            if batch.cancelled_at is None:
                batch.cancelled_at = now_ts(self._clock)
                await (
                    self._db.table(self._table)
                    .where("id", batch_id)
                    .update({"cancelled_at": batch.cancelled_at})
                )
        return batch

    async def delete(self, batch_id: str) -> bool:
        self._hooks.pop(batch_id, None)
        deleted = await self._db.table(self._table).where("id", batch_id).delete()
        return int(deleted) > 0
