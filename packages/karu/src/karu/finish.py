"""Unit-of-work finish callbacks executing outside active DB transactions."""

from __future__ import annotations

from typing import Any

from karu._internal.lifecycle import FinishCallback
from karu._internal.scope import require_unit, snapshot_for_finish

__all__ = ["on_finish", "on_finish_for"]


def on_finish(fn: FinishCallback) -> None:
    """Register fn to run when the active UnitScope finishes (with _tx_scope cleared)."""
    unit = require_unit("karu.on_finish")
    if unit.finisher is None:
        raise RuntimeError(
            "karu.on_finish requires a unit of work created with finish support enabled."
        )
    unit.finisher.register(fn, snapshot_for_finish())


def on_finish_for(key: Any, fn: FinishCallback) -> None:
    """Register or replace a keyed callback to run when the active UnitScope finishes."""
    unit = require_unit("karu.on_finish_for")
    if unit.finisher is None:
        raise RuntimeError(
            "karu.on_finish_for requires a unit of work created with finish support enabled."
        )
    unit.finisher.register_for(key, fn, snapshot_for_finish())
