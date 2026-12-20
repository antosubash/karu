"""probe_runs: execution log used to *prove* queue semantics across worker processes."""

from __future__ import annotations

from karu.migrate import Migration
from karu.schema import Schema


async def up(schema: Schema) -> None:
    await schema.create(
        "probe_runs",
        lambda t: (
            t.id(),
            t.string("kind", 24),
            t.string("key", 120),
            t.integer("pid"),
            t.float_("started_at"),
            t.float_("finished_at"),
            t.index(["kind", "key"]),
        ),
    )


MIGRATION = Migration(name="m20260101000003_create_probe_runs", up=up)
