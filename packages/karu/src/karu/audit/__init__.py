"""Automatic field-level audit trail for SQLAlchemy ORM models."""

from __future__ import annotations

import builtins
from datetime import datetime
from typing import Any

from karu._internal.scope import require_app
from karu.audit.manager import AuditManager, is_paused, paused
from karu.audit.store import (
    DatabaseAuditStore,
    MemoryAuditStore,
    audit_migration,
    create_audit_table,
)
from karu.audit.types import (
    VALID_AUDIT_ACTIONS,
    AuditAction,
    AuditConfig,
    AuditEntry,
    AuditStore,
    resolve_entity_type,
)

__all__ = [
    "VALID_AUDIT_ACTIONS",
    "AuditAction",
    "AuditConfig",
    "AuditEntry",
    "AuditManager",
    "AuditStore",
    "DatabaseAuditStore",
    "MemoryAuditStore",
    "audit_migration",
    "create_audit_table",
    "for_entity",
    "is_paused",
    "list",
    "paused",
    "prune_before",
]


def _manager(fn_name: str) -> AuditManager:
    return require_app(fn_name).audit


async def list(
    *,
    entity_type: str | None = None,
    entity_id: str | None = None,
    action: str | None = None,
    user_id: str | None = None,
    request_id: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    limit: int = 50,
    offset: int = 0,
) -> builtins.list[AuditEntry]:
    """Return matching audit entries from the active App's audit store, newest first."""
    return await _manager("karu.audit.list()").list(
        entity_type=entity_type,
        entity_id=entity_id,
        action=action,
        user_id=user_id,
        request_id=request_id,
        since=since,
        until=until,
        limit=limit,
        offset=offset,
    )


async def for_entity(
    entity_type: str | type[Any],
    entity_id: object,
    *,
    limit: int = 50,
    offset: int = 0,
) -> builtins.list[AuditEntry]:
    """Return audit history for one entity (accepting a model class or entity_type string)."""
    return await _manager("karu.audit.for_entity()").list(
        entity_type=resolve_entity_type(entity_type),
        entity_id=str(entity_id),
        limit=limit,
        offset=offset,
    )


async def prune_before(moment: datetime) -> int:
    """Delete audit entries older than ``moment`` on the active App."""
    return await _manager("karu.audit.prune_before()").prune_before(moment)
