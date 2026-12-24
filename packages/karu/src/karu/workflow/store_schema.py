"""Tables and migration for ``DatabaseWorkflowStore``."""

from __future__ import annotations

from typing import Any

__all__ = ["create_workflow_tables", "workflows_migration"]


async def create_workflow_tables(
    schema: Any,
    *,
    runs_table: str = "workflow_runs",
    history_table: str = "workflow_history",
    signals_table: str = "workflow_signals",
) -> None:
    """Create ``workflow_runs``, ``workflow_history``, and ``workflow_signals`` tables."""
    from karu.db.dialect import validate_identifier

    runs = validate_identifier(runs_table)
    history = validate_identifier(history_table)
    signals = validate_identifier(signals_table)

    if not await schema.has_table(runs):

        def _runs_bp(bp: Any) -> None:
            bp.string("id", 64).primary()
            bp.string("name", 255)
            bp.string("status", 32)
            bp.text("payload_json")
            bp.text("result_json").nullable()
            bp.text("error").nullable()
            bp.timestamp_tz("wake_at").nullable()
            bp.string("waiting_signal", 255).nullable()
            bp.string("parent_run_id", 64).nullable()
            bp.string("queue", 191).nullable()
            bp.timestamp_tz("created_at")
            bp.timestamp_tz("updated_at")
            bp.timestamp_tz("completed_at").nullable()
            bp.string("lease_token", 32).nullable()
            bp.timestamp_tz("leased_until").nullable()
            bp.index(("status", "updated_at"), name=f"{runs}_status_idx")
            bp.index(("parent_run_id",), name=f"{runs}_parent_idx")

        await schema.create(runs, _runs_bp)

    if not await schema.has_table(history):

        def _history_bp(bp: Any) -> None:
            bp.id("seq")
            bp.string("run_id", 64)
            bp.string("kind", 32)
            bp.string("event_key", 255)
            bp.text("payload_json")
            bp.timestamp_tz("created_at")
            bp.unique(("run_id", "kind", "event_key"), name=f"{history}_run_kind_key_uq")

        await schema.create(history, _history_bp)

    if not await schema.has_table(signals):

        def _signals_bp(bp: Any) -> None:
            bp.id()
            bp.string("run_id", 64)
            bp.string("name", 255)
            bp.text("payload_json")
            bp.timestamp_tz("consumed_at").nullable()
            bp.timestamp_tz("created_at")
            bp.index(("run_id", "name", "consumed_at"), name=f"{signals}_pending_idx")

        await schema.create(signals, _signals_bp)


def workflows_migration(
    *,
    name: str = "0000_create_workflow_tables",
    runs_table: str = "workflow_runs",
    history_table: str = "workflow_history",
    signals_table: str = "workflow_signals",
) -> Any:
    """Return a forward-only ``Migration`` creating durable workflow tables."""
    from karu.db.dialect import validate_identifier
    from karu.migrate import Migration

    runs = validate_identifier(runs_table)
    history = validate_identifier(history_table)
    signals = validate_identifier(signals_table)

    async def _up(schema: Any) -> None:
        await create_workflow_tables(
            schema,
            runs_table=runs,
            history_table=history,
            signals_table=signals,
        )

    return Migration(name=name, up=_up)
