"""Reusable backend-agnostic contract suite for Karu runtime settings stores."""

from __future__ import annotations

from contextlib import suppress
from typing import Any

from karu.testing.contracts._helpers import require_capability as check

__all__ = ["contract_settings_store"]


async def contract_settings_store(store: Any) -> None:
    """Exercise ``SettingStore``: missing lookup, set, upsert, get_all, delete."""
    key_a = "__karu_contract_setting_a__"
    key_b = "__karu_contract_setting_b__"

    try:
        found, val = await store.get(key_a)
        check(found is False and val is None, f"missing get() returned {(found, val)!r}")

        await store.set(key_a, "hello")
        found, val = await store.get(key_a)
        check(found is True and val == "hello", f"expected (True, 'hello'), got {(found, val)!r}")

        # False / 0 / "" are stored overrides, distinct from missing
        await store.set(key_b, False)
        found, val = await store.get(key_b)
        check(found is True and val is False, f"expected (True, False), got {(found, val)!r}")

        # Upsert overwrites existing value
        await store.set(key_a, 42)
        found, val = await store.get(key_a)
        check(found is True and val == 42, f"upsert mismatch: got {(found, val)!r}")

        # get_all includes all stored keys
        all_values = await store.get_all()
        check(
            all_values.get(key_a) == 42 and all_values.get(key_b) is False,
            f"get_all() mismatch: {all_values!r}",
        )

        # Delete removes only targeted key
        await store.delete(key_a)
        found, val = await store.get(key_a)
        check(found is False and val is None, f"deleted key must return (False, None), got {val!r}")
        found, val = await store.get(key_b)
        check(found is True and val is False, "sibling key must remain intact after delete()")

        # Deleting missing key is a no-op
        await store.delete(key_a)
    finally:
        with suppress(Exception):
            await store.delete(key_a)
        with suppress(Exception):
            await store.delete(key_b)
