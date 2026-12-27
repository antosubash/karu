"""Schema helper for SQL queue tables (jobs, failed_jobs, job_batches)."""

from __future__ import annotations

from collections.abc import Collection
from typing import TYPE_CHECKING

from karu.db.dialect import validate_identifier
from karu.schema.blueprint import Blueprint
from karu.schema.runner import Schema

if TYPE_CHECKING:
    from karu.migrate import Migration

__all__ = ["create_queue_tables", "queue_migration"]


def _job_indexes(jobs: str) -> dict[str, tuple[tuple[str, ...], str]]:
    """Return the columns and the condition of each index that ``DatabaseDriver.pop`` needs."""
    return {
        f"{jobs}_wait_idx": (("queue", "available_at", "id"), "reserved_at IS NULL"),
        f"{jobs}_held_idx": (("queue", "reserved_at"), "reserved_at IS NOT NULL"),
    }


def _index_jobs(bp: Blueprint, *, existing: Collection[str] = ()) -> None:
    for name, (columns, where) in _job_indexes(bp.table).items():
        if name not in existing:
            bp.index(columns, name=name, where=where)


async def _upgrade_indexes(schema: Schema, jobs: str) -> None:
    existing = {str(idx["name"]) for idx in await schema.indexes(jobs)}
    replaced = f"{jobs}_ready_idx"
    if replaced not in existing and existing.issuperset(_job_indexes(jobs)):
        return

    def _change(bp: Blueprint) -> None:
        if replaced in existing:
            bp.drop_index(replaced)
        _index_jobs(bp, existing=existing)

    await schema.alter(jobs, _change)


async def create_queue_tables(
    schema: Schema,
    *,
    jobs_table: str = "jobs",
    failed_table: str = "failed_jobs",
    batches_table: str = "job_batches",
) -> None:
    """Create the jobs, failed_jobs and job_batches tables, or what is missing of them.

    Tables that exist keep their rows. A jobs table from Karu 0.0.8 or older gets the indexes that
    keep a long queue fast.
    """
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
            _index_jobs(bp)

        await schema.create(jobs, _jobs_bp)
    else:
        await _upgrade_indexes(schema, jobs)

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


def queue_migration(
    *,
    name: str = "0000_create_queue_tables",
    jobs_table: str = "jobs",
    failed_table: str = "failed_jobs",
    batches_table: str = "job_batches",
) -> Migration:
    """Return a forward-only ``Migration`` creating jobs, failed_jobs, and job_batches tables."""
    from karu.migrate import Migration

    jobs = validate_identifier(jobs_table)
    failed = validate_identifier(failed_table)
    batches = validate_identifier(batches_table)

    async def _up(schema: Schema) -> None:
        await create_queue_tables(
            schema,
            jobs_table=jobs,
            failed_table=failed,
            batches_table=batches,
        )

    return Migration(name=name, up=_up)
