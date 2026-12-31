"""Per-App AuditManager and ContextVar-scoped pause control."""

from __future__ import annotations

import builtins
import contextlib
import contextvars
from collections.abc import Generator, Sequence
from datetime import datetime
from typing import Any

from karu.audit.types import AuditConfig, AuditEntry, AuditStore

__all__ = ["AuditManager", "is_paused", "paused"]

_audit_paused: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "karu_audit_paused", default=False
)


@contextlib.contextmanager
def paused() -> Generator[None]:
    """Temporarily disable automatic audit recording in the current async context."""
    token = _audit_paused.set(True)
    try:
        yield
    finally:
        _audit_paused.reset(token)


def is_paused() -> bool:
    """Return True if automatic audit recording is paused in the current async context."""
    return _audit_paused.get()


class AuditManager:
    """Per-App manager owning audit configuration, redaction rules, and storage."""

    __slots__ = ("_config", "_extra_secret_keys", "_store")

    def __init__(
        self,
        *,
        store: AuditStore | None = None,
        config: AuditConfig | None = None,
        extra_secret_keys: tuple[str, ...] = (),
    ) -> None:
        self._config = config if config is not None else AuditConfig(enabled=False)
        self._store = store
        self._extra_secret_keys = tuple(extra_secret_keys)

    @property
    def config(self) -> AuditConfig:
        return self._config

    @property
    def store(self) -> AuditStore | None:
        return self._store

    @property
    def extra_secret_keys(self) -> tuple[str, ...]:
        return self._extra_secret_keys

    def is_enabled(self) -> bool:
        """Return True when audit recording is enabled and backed by a store."""
        return self._config.enabled and self._store is not None

    def should_audit(self, model_cls: type[Any]) -> bool:
        """Return True if changes to ``model_cls`` should be recorded."""
        if not self.is_enabled() or is_paused():
            return False
        explicit = getattr(model_cls, "__audit__", None)
        if explicit is False:
            return False
        if explicit is True:
            return True
        return self._config.mode == "all"

    async def write(self, entries: Sequence[AuditEntry]) -> None:
        """Persist audit entries to the configured store."""
        if not entries or not self.is_enabled() or self._store is None:
            return
        await self._store.write(entries)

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
        if self._store is None:
            return []
        return await self._store.list(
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

    async def prune_before(self, moment: datetime) -> int:
        """Delete audit entries older than ``moment`` and return the count removed."""
        if self._store is None:
            return 0
        return await self._store.prune_before(moment)


def build_audit_manager(app: Any) -> AuditManager:
    """Create the per-App AuditManager lazily from ``Options.audit`` and ``Options.audit_store``."""
    from karu._internal.callables import resolve_option_or_factory
    from karu.audit.store import DatabaseAuditStore

    raw = app.options.audit
    if raw is None or raw is False:
        return AuditManager(
            store=None,
            config=AuditConfig(enabled=False),
            extra_secret_keys=app.options.log_secret_keys,
        )
    config = AuditConfig() if raw is True else raw
    if not isinstance(config, AuditConfig):
        raise TypeError(f"Options.audit must be bool, AuditConfig, or None; got {raw!r}.")
    if not config.enabled:
        return AuditManager(
            store=None,
            config=config,
            extra_secret_keys=app.options.log_secret_keys,
        )
    store_opt = app.options.audit_store
    if store_opt is not None:
        store = resolve_option_or_factory(store_opt, app)
    else:
        store = DatabaseAuditStore(app, table=config.table)
    return AuditManager(
        store=store,
        config=config,
        extra_secret_keys=app.options.log_secret_keys,
    )
