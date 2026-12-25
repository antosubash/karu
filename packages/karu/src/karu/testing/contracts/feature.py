"""Reusable backend-agnostic contract suite for Karu feature stores."""

from __future__ import annotations

from contextlib import suppress
from typing import Any

from karu.testing.contracts._helpers import require_capability as check

__all__ = ["contract_feature_store"]


async def contract_feature_store(store: Any) -> None:
    """Exercise ``FeatureStore``: lookup, upsert, add, rich values, update_all, delete, purge."""
    flag_a = "__karu_contract_flag_a__"
    flag_b = "__karu_contract_flag_b__"
    scope_1 = "User:1"
    scope_2 = "User:2"

    try:
        # Missing entry returns (False, None)
        found, val = await store.get(flag_a, scope_1)
        check(found is False and val is None, f"missing get() returned {(found, val)!r}")

        # Set and get boolean value
        await store.set(flag_a, scope_1, True)
        found, val = await store.get(flag_a, scope_1)
        check(found is True and val is True, f"expected (True, True), got {(found, val)!r}")

        # Storing False is distinct from missing
        await store.set(flag_a, scope_2, False)
        found, val = await store.get(flag_a, scope_2)
        check(found is True and val is False, f"expected (True, False), got {(found, val)!r}")

        # Add stores a value only once
        check(await store.add(flag_a, scope_2, True) is False, "add() must not overwrite a value")
        found, val = await store.get(flag_a, scope_2)
        check(found is True and val is False, "a refused add() must keep the stored value")
        check(await store.add(flag_b, scope_2, "first") is True, "add() must store a new value")
        found, val = await store.get(flag_b, scope_2)
        check(found is True and val == "first", f"add() stored {(found, val)!r}")
        await store.delete(flag_b, scope_2)

        # Upsert overwrites existing entry with rich JSON-serializable variant value
        variant = {"plan": "pro", "limits": [10, 20], "enabled": True}
        await store.set(flag_a, scope_1, variant)
        found, val = await store.get(flag_a, scope_1)
        check(found is True and val == variant, f"upsert mismatch: got {(found, val)!r}")

        # Second feature flag
        await store.set(flag_b, scope_1, "variant-b")
        names = await store.stored_names()
        check(flag_a in names and flag_b in names, f"stored_names() missing flags: {names!r}")

        # update_all changes only stored scopes of that flag
        changed = await store.update_all(flag_a, {"plan": "team"})
        check(changed == 2, f"expected update_all() to change 2 scopes, got {changed}")
        for scope in (scope_1, scope_2):
            found, val = await store.get(flag_a, scope)
            check(found is True and val == {"plan": "team"}, f"update_all() missed {scope}")
        found, val = await store.get(flag_a, "User:3")
        check(found is False, "update_all() must not create entries for unseen scopes")
        found, val = await store.get(flag_b, scope_1)
        check(found is True and val == "variant-b", "update_all() must leave other flags alone")
        check(await store.update_all("__karu_contract_absent__", True) == 0, "absent flag")
        await store.set(flag_a, scope_1, variant)

        # get_many is optional
        if hasattr(store, "get_many"):
            pairs = [(flag_a, scope_1), (flag_b, scope_1), (flag_b, scope_2), (flag_a, "User:3")]
            many = await store.get_many(pairs)
            expected = {(flag_a, scope_1): variant, (flag_b, scope_1): "variant-b"}
            check(many == expected, f"get_many() must return the stored pairs only, got {many!r}")
            check(await store.get_many([]) == {}, "get_many([]) must return nothing")

        # Delete removes only the targeted (name, scope) pair
        await store.delete(flag_a, scope_2)
        found, val = await store.get(flag_a, scope_2)
        check(found is False and val is None, "deleted scope must return (False, None)")
        found, val = await store.get(flag_a, scope_1)
        check(found is True and val == variant, "sibling scope must remain intact after delete()")

        # Purge specific names removes only matching features
        removed_named = await store.purge([flag_a])
        check(removed_named == 1, f"expected purge([flag_a]) to remove 1 row, got {removed_named}")
        found, _ = await store.get(flag_a, scope_1)
        check(found is False, "purged feature must not be found")
        found, val = await store.get(flag_b, scope_1)
        check(found is True and val == "variant-b", "unpurged feature must remain")

        # Purge empty list is a no-op
        check(await store.purge([]) == 0, "purge([]) must return 0")

        # Purge all removes remaining entries
        removed_all = await store.purge()
        check(removed_all >= 1, f"expected purge() to remove >= 1 row, got {removed_all}")
        found, _ = await store.get(flag_b, scope_1)
        check(found is False, "purge() must remove all stored features")
    finally:
        with suppress(Exception):
            await store.purge([flag_a, flag_b])
