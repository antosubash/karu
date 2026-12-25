"""Schema helper for SQL queue tables (jobs, failed_jobs, job_batches)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from karu.db.dialect import validate_identifier
from karu.schema.blueprint import Blueprint
from karu.schema.runner import Schema

if TYPE_CHECKING:
    from karu.migrate import Migration

__all__ = ["create_queue_tables", "queue_migration"]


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
