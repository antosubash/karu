"""AuditFake: swap an App's AuditManager for an in-memory recording fake in tests."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from typing import Any

from karu.audit.manager import AuditManager
from karu.audit.store import MemoryAuditStore
from karu.audit.types import AuditConfig, AuditEntry, resolve_entity_type
from karu.testing._fakes import InstalledFake, track

__all__ = ["AuditFake", "fake_audit"]


class AuditFake(InstalledFake):
    """Swap ``app.audit`` with a fresh in-memory recording ``AuditManager``."""

    reads = ("entries",)

    def __init__(self, app_or_client: Any, *, config: AuditConfig | None = None) -> None:
        self._app = getattr(app_or_client, "app", app_or_client)
        self._store = MemoryAuditStore()
        base_config = config if config is not None else self._app.audit.config
        effective_config = replace(base_config, enabled=True)
        self._manager = AuditManager(
            store=self._store,
            config=effective_config,
            extra_secret_keys=self._app.audit.extra_secret_keys,
        )
        super().__init__(self._app.swap_audit, self._manager)

    @property
    def manager(self) -> AuditManager:
        return self._manager

    @property
    def entries(self) -> list[AuditEntry]:
        """All recorded audit entries in insertion order."""
        return self._store.entries()

    def clear(self) -> None:
        """Clear all recorded audit entries."""
        self._store.clear()

    def assert_nothing_recorded(self) -> None:
        """Assert that no audit entries were recorded."""
        recorded = self.entries
        if recorded:
            raise AssertionError(
                f"Expected no audit entries to be recorded, got {len(recorded)}: {recorded!r}"
            )

    def assert_recorded(
        self,
        entity_type: str | type[Any],
        *,
        action: str | None = None,
        entity_id: object | None = None,
        user_id: str | None = None,
        request_id: str | None = None,
        fields: Iterable[str] | None = None,
        times: int | None = None,
    ) -> list[AuditEntry]:
        """Assert that a matching audit entry was recorded and return all matches."""
        resolved_type = resolve_entity_type(entity_type)
        expected_id = None if entity_id is None else str(entity_id)
        required_fields = None if fields is None else set(fields)
        matches = [
            entry
            for entry in self.entries
            if entry.entity_type == resolved_type
            and (action is None or entry.action == action)
            and (expected_id is None or entry.entity_id == expected_id)
            and (user_id is None or entry.user_id == user_id)
            and (request_id is None or entry.request_id == request_id)
            and (required_fields is None or required_fields.issubset(entry.changes.keys()))
        ]
        if times is None and not matches:
            raise AssertionError(
                f"Expected audit entry for {resolved_type!r} (action={action!r}, "
                f"entity_id={expected_id!r}, user_id={user_id!r}, request_id={request_id!r}, "
                f"fields={required_fields!r}); recorded: {self.entries!r}"
            )
        if times is not None and len(matches) != times:
            raise AssertionError(
                f"Expected {times} audit entry(ies) for {resolved_type!r} "
                f"(action={action!r}), got {len(matches)}: {matches!r}"
            )
        return matches

    def assert_not_recorded(
        self,
        entity_type: str | type[Any],
        *,
        action: str | None = None,
        entity_id: object | None = None,
    ) -> None:
        """Assert that no matching audit entry was recorded."""
        self.assert_recorded(entity_type, action=action, entity_id=entity_id, times=0)


def fake_audit(app_or_client: Any, *, config: AuditConfig | None = None) -> AuditFake:
    """Return an AuditFake for an App or TestClient (use as ``with``/``async with``)."""
    return track(app_or_client, AuditFake(app_or_client, config=config), "fake_audit")
