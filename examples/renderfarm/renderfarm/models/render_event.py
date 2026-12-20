"""RenderEvent: append-only timeline (listeners, batch callbacks, finalisation)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from karu import model


@model.dataclass(kw_only=True, slots=False, table="render_events")
class RenderEvent(model.Model):
    id: Annotated[int | None, model.pk()] = None
    render_id: int | None = None
    kind: str
    source_pid: int = 0
    detail: str | None = None
    created_at: Annotated[datetime | None, model.created_at_col()] = None
