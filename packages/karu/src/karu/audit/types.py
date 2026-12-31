"""Types, configuration, and store protocol for Karu's ORM audit trail."""

from __future__ import annotations

import builtins
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol, runtime_checkable

from karu._internal.strings import validate_sql_identifier

type AuditAction = Literal["create", "update", "delete", "soft_delete", "restore"]

VALID_AUDIT_ACTIONS: frozenset[str] = frozenset(
    {"create", "update", "delete", "soft_delete", "restore"}
)

__all__ = [
    "VALID_AUDIT_ACTIONS",
    "AuditAction",
    "AuditConfig",
    "AuditEntry",
    "AuditStore",
    "resolve_entity_type",
]


def resolve_entity_type(entity_type: str | type[Any]) -> str:
    """Return the recorded ``entity_type`` string for a model class or raw name."""
    if isinstance(entity_type, type):
        return getattr(entity_type, "__audit_type__", None) or entity_type.__name__
    return entity_type


@dataclass(frozen=True, slots=True)
class AuditEntry:
    """One recorded change to an ORM model row."""

    entity_type: str
    entity_id: str
    action: AuditAction
    changes: dict[str, dict[str, Any]]
    created_at: datetime
    user_id: str | None = None
    request_id: str | None = None
    id: int | None = None


@dataclass(frozen=True, slots=True)
class AuditConfig:
    """Per-App configuration for automatic ORM model audit logging.

    ``mode="opt_in"`` (default) audits models that inherit ``orm.Auditable`` or set
    ``__audit__ = True``. ``mode="all"`` audits every ``orm.Model`` unless it sets
    ``__audit__ = False``.
    """

    enabled: bool = True
    mode: Literal["opt_in", "all"] = "opt_in"
    exclude_fields: frozenset[str] = frozenset({"updated_at"})
    redact_fields: frozenset[str] = frozenset()
    table: str = "audit_logs"

    def __post_init__(self) -> None:
        if self.mode not in ("opt_in", "all"):
            raise ValueError(f"AuditConfig.mode must be 'opt_in' or 'all', got {self.mode!r}.")
        object.__setattr__(self, "table", validate_sql_identifier(self.table))
        if not isinstance(self.exclude_fields, frozenset):
            object.__setattr__(self, "exclude_fields", frozenset(self.exclude_fields))
        if not isinstance(self.redact_fields, frozenset):
            object.__setattr__(self, "redact_fields", frozenset(self.redact_fields))


@runtime_checkable
class AuditStore(Protocol):
    """Storage backend for field-level audit entries."""

    async def write(self, entries: Sequence[AuditEntry]) -> None:
        """Persist one or more audit entries."""
        ...

    async def list(
        self,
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
        """Return matching audit entries ordered newest-first."""
        ...

    async def prune_before(self, moment: datetime) -> int:
        """Delete audit entries older than ``moment`` and return the count removed."""
        ...
