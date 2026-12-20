"""Render: one run of a scene, split into per-frame jobs."""

from __future__ import annotations

from dataclasses import field
from datetime import datetime
from typing import Annotated

from karu import model

# queued -> running -> assembling -> done | failed
STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_ASSEMBLING = "assembling"
STATUS_DONE = "done"
STATUS_FAILED = "failed"


@model.dataclass(kw_only=True, slots=False, table="renders")
class Render(model.Model):
    id: Annotated[int | None, model.pk()] = None
    scene_id: int
    status: str = STATUS_QUEUED
    total_frames: int = 0
    connection: str = "database"
    batch_id: str | None = None
    output_path: str | None = None
    checksum: str | None = None
    finished_at: datetime | None = None
    created_at: Annotated[datetime | None, model.created_at_col()] = None
    updated_at: Annotated[datetime | None, model.updated_at_col()] = None
    scene: Annotated[Scene | None, model.BelongsTo(foreign_key="scene_id")] = field(
        default=None, init=False, repr=False
    )
    frames: Annotated[list[Frame], model.HasMany(foreign_key="render_id")] = field(
        default_factory=list, init=False, repr=False
    )


# Imported last on purpose: karu resolves relation targets lazily from module globals,
# and ``TYPE_CHECKING``-only imports are invisible at runtime (see FINDINGS.md).
from renderfarm.models.frame import Frame  # noqa: E402
from renderfarm.models.scene import Scene  # noqa: E402
