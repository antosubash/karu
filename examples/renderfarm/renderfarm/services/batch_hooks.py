"""Batch ``then`` / ``catch`` / ``finally`` callbacks.

These are *process-local* with ``DatabaseBatchStore`` — they only fire if the process that
dispatched the batch also executes the last job. They are registered anyway so tests (and
FINDINGS.md) can measure exactly what happens across processes.
"""

from __future__ import annotations

from karu.queue.chains import Batch
from renderfarm.services import events_log


def _render_id(batch: Batch) -> int | None:
    name = batch.name or ""
    return int(name.removeprefix("render-")) if name.startswith("render-") else None


async def on_then(batch: Batch) -> None:
    await events_log.record(_render_id(batch), "batch.then", batch.id)


async def on_catch(batch: Batch) -> None:
    await events_log.record(_render_id(batch), "batch.catch", batch.id)


async def on_finally(batch: Batch) -> None:
    await events_log.record(_render_id(batch), "batch.finally", batch.id)
