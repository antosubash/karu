"""Scene: an uploaded render description (soft-deletable)."""

from __future__ import annotations

from dataclasses import field
from datetime import datetime
from typing import Annotated

from karu import model


@model.dataclass(kw_only=True, slots=False, table="scenes")
class Scene(model.Model):
    """Uploaded scene file plus the number of frames a render of it produces."""

    id: Annotated[int | None, model.pk()] = None
    name: str
    path: str
    size: int = 0
    frames: int = 10
    preview_path: str | None = None
    created_at: Annotated[datetime | None, model.created_at_col()] = None
    updated_at: Annotated[datetime | None, model.updated_at_col()] = None
    deleted_at: Annotated[datetime | None, model.soft_delete_col()] = None
    renders: Annotated[list[Render], model.HasMany(foreign_key="scene_id")] = field(
        default_factory=list, init=False, repr=False
    )


# Imported last on purpose: karu resolves relation targets lazily from module globals,
# and ``TYPE_CHECKING``-only imports are invisible at runtime (see FINDINGS.md).
from renderfarm.models.render import Render  # noqa: E402
