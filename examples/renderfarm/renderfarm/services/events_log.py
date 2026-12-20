"""Append-only render timeline (also proves *which process* ran each hook)."""

from __future__ import annotations

import os

from karu import model
from renderfarm.models import RenderEvent


async def record(render_id: int | None, kind: str, detail: str | None = None) -> None:
    await model.create(
        RenderEvent,
        {"render_id": render_id, "kind": kind, "source_pid": os.getpid(), "detail": detail},
    )
