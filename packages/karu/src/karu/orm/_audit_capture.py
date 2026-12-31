"""Two-phase per-App SQLAlchemy session audit capture (before_flush + after_flush_postexec)."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Mapper, RelationshipDirection, Session
from sqlalchemy.util import await_only

from karu._internal.json import prepare_for_json
from karu._internal.scope import current_unit, get_log_attrs
from karu.audit.manager import AuditManager
from karu.audit.types import AuditAction, AuditEntry, resolve_entity_type
from karu.dates import now
from karu.log.scrubber import REDACTED, is_refused_secret, scrub_value
from karu.orm._output import hidden_names
from karu.orm.model import Model, SoftDeletes

__all__ = ["AuditCapture"]

_SERIALIZE_DIRECT_TYPES = (datetime, date, time, Decimal, UUID)


@dataclass(slots=True)
class _PendingAudit:
    instance: Model
    entity_type: str
    entity_id: str | None
    action: AuditAction
    changes: dict[str, dict[str, Any]]
    user_id: str | None
    request_id: str | None
    created_at: datetime
    pre_flush_fks: dict[str, Any] = field(default_factory=dict)


class AuditCapture:
    """Two-phase audit tracker attached to a single ``ModelSession`` instance.

    Phase 1 (``before_flush`` / ``before_delete``): snapshot diffs from ``session.new``,
    ``session.dirty``, ``session.deleted``, and children moved across ``ONETOMANY`` /
    ``MANYTOONE`` relationships while SQLAlchemy attribute history is intact.

    Phase 2 (``after_flush``): resolve DB-assigned primary keys, newly populated defaults,
    and relationship-synchronized foreign keys from flushed instances, then persist entries
    via the active ``App``'s ``AuditManager`` inside the same database transaction.
    """

    __slots__ = ("_captured_deletes", "_manager", "_pending")

    def __init__(self) -> None:
        self._pending: list[_PendingAudit] = []
        self._captured_deletes: set[int] = set()
        self._manager: AuditManager | None = None

    def clear(self) -> None:
        """Drop any uncommitted pending snapshots (e.g. after a rollback)."""
        self._pending.clear()
        self._captured_deletes.clear()
        self._manager = None

    def before_flush(self, session: Session) -> None:
        """Phase 1: capture pending create, update, soft_delete, restore, and delete diffs."""
        self.clear()
        manager = _active_manager()
        if manager is None:
            return
        self._manager = manager
        user_id, request_id = _actor_metadata()
        moment = now()

        for obj in session.new:
            if isinstance(obj, Model) and manager.should_audit(type(obj)):
                self._pending.append(
                    _PendingAudit(
                        instance=obj,
                        entity_type=resolve_entity_type(type(obj)),
                        entity_id=None,
                        action="create",
                        changes={},
                        user_id=user_id,
                        request_id=request_id,
                        created_at=moment,
                    )
                )

        # Collect both dirty objects and persistent children moved via ONETOMANY collections.
        candidates: list[Model] = []
        seen_candidates: set[int] = set()
        for obj in session.dirty:
            if isinstance(obj, Model):
                seen_candidates.add(id(obj))
                candidates.append(obj)
        for parent in (*session.new, *session.dirty):
            if not isinstance(parent, Model):
                continue
            for child in _moved_children(parent):
                if (
                    child in session
                    and sa.inspect(child).persistent
                    and id(child) not in seen_candidates
                ):
                    seen_candidates.add(id(child))
                    candidates.append(child)

        for obj in candidates:
            if obj in session.deleted or not manager.should_audit(type(obj)):
                continue
            state: Any = sa.inspect(obj)
            if state.persistent and state.mapper._is_orphan(state):
                continue
            pending = _snapshot_dirty(obj, manager, user_id, request_id, moment)
            if pending is not None:
                self._pending.append(pending)

        for obj in session.deleted:
            if isinstance(obj, Model) and manager.should_audit(type(obj)):
                self._record_delete(obj, manager, user_id, request_id, moment)

    def before_delete(self, instance: Model) -> None:
        """Capture cascade-deleted models discovered during flush."""
        manager = self._manager if self._manager is not None else _active_manager()
        if manager is None or not manager.should_audit(type(instance)):
            return
        if id(instance) in self._captured_deletes:
            return
        self._manager = manager
        user_id, request_id = _actor_metadata()
        self._record_delete(instance, manager, user_id, request_id, now())

    def after_flush(self) -> None:
        """Phase 2: resolve DB-assigned PKs/FKs and persist audit entries in the active tx."""
        pending, manager = self._pending, self._manager
        self._pending = []
        self._captured_deletes.clear()
        self._manager = None
        if not pending or manager is None or not manager.is_enabled():
            return

        entries: list[AuditEntry] = []
        for item in pending:
            if item.action == "create":
                entity_id = _resolve_entity_id(item.instance)
                changes = _snapshot_created(item.instance, manager)
            else:
                entity_id = item.entity_id or _resolve_entity_id(item.instance)
                changes = item.changes
                if item.pre_flush_fks:
                    _reconcile_fks(item.instance, item.pre_flush_fks, changes, manager)
                if not changes and item.action == "update":
                    continue
            entries.append(
                AuditEntry(
                    entity_type=item.entity_type,
                    entity_id=entity_id,
                    action=item.action,
                    changes=changes,
                    user_id=item.user_id,
                    request_id=item.request_id,
                    created_at=item.created_at,
                )
            )

        if entries:
            await_only(manager.write(entries))

    def _record_delete(
        self,
        instance: Model,
        manager: AuditManager,
        user_id: str | None,
        request_id: str | None,
        moment: datetime,
    ) -> None:
        self._captured_deletes.add(id(instance))
        self._pending.append(
            _PendingAudit(
                instance=instance,
                entity_type=resolve_entity_type(type(instance)),
                entity_id=_resolve_entity_id(instance),
                action="delete",
                changes=_snapshot_deleted(instance, manager),
                user_id=user_id,
                request_id=request_id,
                created_at=moment,
            )
        )


def _active_manager() -> AuditManager | None:
    unit = current_unit()
    if unit is None:
        return None
    manager: AuditManager | None = getattr(unit.app, "audit", None)
    if manager is None or not manager.is_enabled():
        return None
    return manager


def _actor_metadata() -> tuple[str | None, str | None]:
    from karu.auth import user as current_user

    actor = current_user()
    user_id = str(actor.auth_id()) if actor is not None else None

    request_id: str | None = None
    unit = current_unit()
    if unit is not None and unit.request is not None:
        rid = getattr(unit.request, "request_id", None)
        if rid:
            request_id = str(rid)
    if request_id is None:
        raw_rid = dict(get_log_attrs()).get("request_id")
        if raw_rid is not None:
            request_id = str(raw_rid)
    return user_id, request_id


def _moved_children(parent: Model) -> Iterator[Model]:
    """Return persistent children whose FK may change because a parent's collection did."""
    state: Any = sa.inspect(parent)
    for relation in state.mapper.relationships:
        if relation.direction is RelationshipDirection.ONETOMANY and not relation.viewonly:
            history = state.attrs[relation.key].history
            yield from (m for m in (*history.added, *history.deleted) if isinstance(m, Model))


def _local_fk_snapshot(state: Any, mapper: Mapper[Any], excluded: frozenset[str]) -> dict[str, Any]:
    """Snapshot current values of local FK columns owned by this model's table."""
    fks: dict[str, Any] = {}
    for attr in mapper.column_attrs:
        key = attr.key
        if key in excluded or key not in state.dict:
            continue
        col = attr.columns[0]
        if getattr(col, "foreign_keys", None):
            fks[key] = state.dict[key]
    return fks


def _reconcile_fks(
    instance: Model,
    pre_flush_fks: dict[str, Any],
    changes: dict[str, dict[str, Any]],
    manager: AuditManager,
) -> None:
    """Capture FK column updates synchronized by SQLAlchemy's unit of work during flush."""
    state: Any = sa.inspect(instance)
    mapper: Mapper[Any] = state.mapper
    excluded, redacted = _field_sets(type(instance), mapper, manager)
    extra = manager.extra_secret_keys
    for key, old_raw in pre_flush_fks.items():
        if key in changes or key in excluded or key not in state.dict:
            continue
        new_raw = state.dict[key]
        if old_raw == new_raw and type(old_raw) is type(new_raw):
            continue
        is_redacted = key in redacted
        changes[key] = {
            "old": _serialize_field(
                old_raw, key=key, is_redacted=is_redacted, extra_secret_keys=extra
            ),
            "new": _serialize_field(
                new_raw, key=key, is_redacted=is_redacted, extra_secret_keys=extra
            ),
        }


def _resolve_entity_id(instance: Model) -> str:
    state: Any = sa.inspect(instance)
    mapper: Mapper[Any] = state.mapper
    parts: list[str] = []
    for col in mapper.primary_key:
        key = mapper.get_property_by_column(col).key
        val = state.dict.get(key)
        parts.append("" if val is None else str(val))
    return ":".join(parts)


def _field_sets(
    model_cls: type[Any], mapper: Mapper[Any], manager: AuditManager
) -> tuple[frozenset[str], frozenset[str]]:
    excluded = manager.config.exclude_fields | frozenset(
        getattr(model_cls, "__audit_exclude__", ())
    )
    redacted = (
        manager.config.redact_fields
        | frozenset(getattr(model_cls, "__audit_redact__", ()))
        | hidden_names(mapper)
    )
    return excluded, redacted


def _serialize_field(
    value: Any,
    *,
    key: str,
    is_redacted: bool,
    extra_secret_keys: tuple[str, ...],
) -> Any:
    if value is None:
        return None
    if is_redacted or is_refused_secret(value):
        return REDACTED
    if isinstance(value, _SERIALIZE_DIRECT_TYPES):
        converted = prepare_for_json(value)
        return scrub_value(converted, key=key, extra_secret_keys=extra_secret_keys)
    scrubbed = scrub_value(value, key=key, extra_secret_keys=extra_secret_keys)
    return prepare_for_json(scrubbed)


def _snapshot_created(instance: Model, manager: AuditManager) -> dict[str, dict[str, Any]]:
    state: Any = sa.inspect(instance)
    mapper: Mapper[Any] = state.mapper
    excluded, redacted = _field_sets(type(instance), mapper, manager)
    extra = manager.extra_secret_keys
    changes: dict[str, dict[str, Any]] = {}
    for attr in mapper.column_attrs:
        key = attr.key
        if key in excluded or key not in state.dict:
            continue
        val = state.dict[key]
        serialized = _serialize_field(
            val, key=key, is_redacted=key in redacted, extra_secret_keys=extra
        )
        changes[key] = {"old": None, "new": serialized}
    return changes


def _snapshot_deleted(instance: Model, manager: AuditManager) -> dict[str, dict[str, Any]]:
    state: Any = sa.inspect(instance)
    mapper: Mapper[Any] = state.mapper
    excluded, redacted = _field_sets(type(instance), mapper, manager)
    extra = manager.extra_secret_keys
    changes: dict[str, dict[str, Any]] = {}
    for attr in mapper.column_attrs:
        key = attr.key
        if key in excluded or key not in state.dict:
            continue
        val = state.dict[key]
        serialized = _serialize_field(
            val, key=key, is_redacted=key in redacted, extra_secret_keys=extra
        )
        changes[key] = {"old": serialized, "new": None}
    return changes


def _snapshot_dirty(
    instance: Model,
    manager: AuditManager,
    user_id: str | None,
    request_id: str | None,
    moment: datetime,
) -> _PendingAudit | None:
    state: Any = sa.inspect(instance)
    mapper: Mapper[Any] = state.mapper
    excluded, redacted = _field_sets(type(instance), mapper, manager)
    extra = manager.extra_secret_keys

    action: AuditAction = "update"
    changes: dict[str, dict[str, Any]] = {}

    for attr in mapper.column_attrs:
        key = attr.key
        history = state.attrs[key].history
        if not history.has_changes():
            continue
        old_raw = history.deleted[0] if history.deleted else None
        new_raw = history.added[0] if history.added else None
        if old_raw == new_raw and type(old_raw) is type(new_raw):
            continue

        if isinstance(instance, SoftDeletes) and key == "deleted_at":
            if old_raw is None and new_raw is not None:
                action = "soft_delete"
            elif old_raw is not None and new_raw is None:
                action = "restore"

        if key in excluded:
            continue

        is_redacted = key in redacted
        changes[key] = {
            "old": _serialize_field(
                old_raw, key=key, is_redacted=is_redacted, extra_secret_keys=extra
            ),
            "new": _serialize_field(
                new_raw, key=key, is_redacted=is_redacted, extra_secret_keys=extra
            ),
        }

    pre_flush_fks = _local_fk_snapshot(state, mapper, excluded)
    if not changes and action == "update" and not pre_flush_fks:
        return None

    return _PendingAudit(
        instance=instance,
        entity_type=resolve_entity_type(type(instance)),
        entity_id=_resolve_entity_id(instance),
        action=action,
        changes=changes,
        user_id=user_id,
        request_id=request_id,
        created_at=moment,
        pre_flush_fks=pre_flush_fks,
    )
