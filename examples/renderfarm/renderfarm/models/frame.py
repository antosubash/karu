"""Frame: one unit of work (a queue job) within a render."""

from __future__ import annotations

from dataclasses import field
from datetime import datetime
from typing import Annotated

from karu import model

# pending -> running -> done | retrying | failed
FRAME_PENDING = "pending"
FRAME_RUNNING = "running"
FRAME_RETRYING = "retrying"
FRAME_DONE = "done"
FRAME_FAILED = "failed"
FRAME_UNSETTLED = (FRAME_PENDING, FRAME_RUNNING, FRAME_RETRYING)


@model.dataclass(kw_only=True, slots=False, table="frames")
class Frame(model.Model):
    id: Annotated[int | None, model.pk()] = None
    render_id: int
    number: int
    status: str = FRAME_PENDING
    runs: int = 0
    poison: bool = False
    flaky: bool = False
    worker_pid: int | None = None
    path: str | None = None
    checksum: str | None = None
    error: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    render: Annotated[Render | None, model.BelongsTo(foreign_key="render_id")] = field(
        default=None, init=False, repr=False
    )


# Imported last on purpose: karu resolves relation targets lazily from module globals,
# and ``TYPE_CHECKING``-only imports are invisible at runtime (see FINDINGS.md).
from renderfarm.models.render import Render  # noqa: E402
