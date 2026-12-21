"""Reusable backend-agnostic contract suite for Karu session stores."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Any

from karu.session.session import generate_session_id
from karu.testing.contracts._helpers import require_capability as check

__all__ = ["contract_session_store"]


async def contract_session_store(store: Any) -> None:
    """Exercise ``SessionStore``: missing ID, write/read/overwrite, destroy, expiry, and gc."""
    missing_id = generate_session_id()
    live_id = generate_session_id()
    expiring_id = generate_session_id()

    try:
        # Missing ID
        check(await store.read(missing_id) is None, "read() on missing ID must return None")
        check(await store.destroy(missing_id) is False, "destroy() on missing ID must return False")

        # Write & read
        payload = {"user": "ada", "roles": ["admin"], "count": 3, "active": True}
        await store.write(live_id, payload, 30.0)
        check(await store.read(live_id) == payload, "read() payload mismatch after write()")

        # Overwrite existing session
        updated = {"user": "ada", "updated": True}
        await store.write(live_id, updated, 30.0)
        check(await store.read(live_id) == updated, "read() payload mismatch after overwrite")

        # Destroy
        check(await store.destroy(live_id) is True, "destroy() on existing ID must return True")
        check(await store.read(live_id) is None, "destroyed session must read as None")
        check(await store.destroy(live_id) is False, "second destroy() must return False")

        # Expiry
        await store.write(expiring_id, {"temp": 1}, 0.06)
        check(
            await store.read(expiring_id) == {"temp": 1},
            "short-lived session must be readable before expiry",
        )
        await asyncio.sleep(0.11)
        check(await store.read(expiring_id) is None, "expired session must read as None")

        # GC
        removed = await store.gc()
        check(isinstance(removed, int) and removed >= 0, f"gc() returned invalid count {removed!r}")
    finally:
        for sid in (missing_id, live_id, expiring_id):
            with suppress(Exception):
                await store.destroy(sid)
