"""Reusable backend-agnostic contract suite for Karu audit stores."""

from __future__ import annotations

from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import Any

from karu.audit.types import AuditEntry
from karu.testing.contracts._helpers import require_capability as check

__all__ = ["contract_audit_store"]


async def contract_audit_store(store: Any) -> None:
    """Exercise ``AuditStore``: write, filtering, ordering, pagination, and pruning."""
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(minutes=5)
    t2 = t0 + timedelta(minutes=10)
    entity = "__karu_contract_audit_entity__"

    e1 = AuditEntry(
        entity_type=entity,
        entity_id="1",
        action="create",
        changes={"name": {"old": None, "new": "Alice"}},
        user_id="user-1",
        request_id="req-1",
        created_at=t0,
    )
    e2 = AuditEntry(
        entity_type=entity,
        entity_id="1",
        action="update",
        changes={"name": {"old": "Alice", "new": "Alicia"}},
        user_id="user-2",
        request_id="req-2",
        created_at=t1,
    )
    e3 = AuditEntry(
        entity_type=entity,
        entity_id="2",
        action="soft_delete",
        changes={"deleted_at": {"old": None, "new": t2.isoformat()}},
        user_id="user-1",
        request_id="req-3",
        created_at=t2,
    )

    try:
        # Empty write is a no-op
        await store.write(())

        await store.write([e1, e2])
        await store.write([e3])

        # Newest-first ordering for entity_type
        all_rows = await store.list(entity_type=entity)
        check(
            [r.action for r in all_rows] == ["soft_delete", "update", "create"],
            f"expected newest-first order, got {[r.action for r in all_rows]!r}",
        )
        check(all(r.id is not None for r in all_rows), "stored entries must have an id")

        # Filter by entity_id
        for_one = await store.list(entity_type=entity, entity_id="1")
        check(len(for_one) == 2, f"expected 2 entries for entity_id='1', got {len(for_one)}")
        check(
            for_one[0].changes == {"name": {"old": "Alice", "new": "Alicia"}},
            f"changes diff round-trip mismatch: {for_one[0].changes!r}",
        )

        # Filter by action, user_id, request_id
        by_action = await store.list(entity_type=entity, action="update")
        check(len(by_action) == 1 and by_action[0].user_id == "user-2", "action filter failed")

        by_user = await store.list(entity_type=entity, user_id="user-1")
        check(len(by_user) == 2, f"user_id filter expected 2, got {len(by_user)}")

        by_req = await store.list(entity_type=entity, request_id="req-3")
        check(len(by_req) == 1 and by_req[0].entity_id == "2", "request_id filter failed")

        # Filter by since / until
        in_window = await store.list(entity_type=entity, since=t1, until=t1)
        check(len(in_window) == 1 and in_window[0].action == "update", "since/until filter failed")

        # Pagination: limit + offset + limit=0
        page2 = await store.list(entity_type=entity, limit=1, offset=1)
        check(len(page2) == 1 and page2[0].action == "update", f"pagination mismatch: {page2!r}")
        check(await store.list(entity_type=entity, limit=0) == [], "limit=0 must return empty list")

        # Prune entries strictly older than t2 (should remove e1 and e2)
        pruned = await store.prune_before(t2)
        check(pruned >= 2, f"expected at least 2 pruned rows, got {pruned}")
        remaining = await store.list(entity_type=entity)
        check(
            len(remaining) == 1 and remaining[0].action == "soft_delete",
            f"expected only e3 to remain after prune, got {remaining!r}",
        )
    finally:
        with suppress(Exception):
            await store.prune_before(t2 + timedelta(days=1))
