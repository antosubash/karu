"""FeatureFake: swap an App's FeatureManager for an in-memory recording fake in tests."""

from __future__ import annotations

import inspect
from typing import Any, Self

from karu._internal.json import json_value
from karu.feature.manager import FeatureManager
from karu.feature.scope import serialize_scope
from karu.feature.store import MemoryFeatureStore
from karu.feature.types import OVERRIDES, FeatureDefinition, validate_feature_name
from karu.testing._fakes import InstalledFake, track

__all__ = ["FeatureFake", "fake_features"]

_UNSET: Any = object()


class FeatureFake(InstalledFake):
    """Swap ``app.features`` with a fresh in-memory recording ``FeatureManager`` (sync or async)."""

    reads = ("checked",)

    def __init__(self, app_or_client: Any) -> None:
        self._app = getattr(app_or_client, "app", app_or_client)
        self._store = MemoryFeatureStore()
        self._checked: list[tuple[str, str, Any]] = []
        existing_defs = self._app.features.definitions_snapshot()
        self._manager = FeatureManager(
            store=self._store,
            definitions=existing_defs,
            on_check=self._record_check,
        )
        super().__init__(self._app.swap_features, self._manager)

    @property
    def checked(self) -> list[tuple[str, str, Any]]:
        """``(name, scope key, value)`` for every check."""
        return self._checked

    def _record_check(self, name: str, scope_key: str, value: Any) -> None:
        self._checked.append((name, scope_key, value))

    @property
    def manager(self) -> FeatureManager:
        return self._manager

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._manager.flush_cache()
        super().__exit__(exc_type, exc, tb)

    def define(
        self,
        name: str,
        resolver: FeatureDefinition,
        *,
        overwrite: bool = True,
    ) -> Self:
        """Define or override a feature resolver on this fake."""
        self._manager.define(name, resolver, overwrite=overwrite)
        return self

    def activate(self, name: str, scope: Any = None, value: Any = True) -> Self:
        """Activate ``name`` with ``value`` (default ``True``) for ``scope``."""
        key = validate_feature_name(name)
        scope_key = serialize_scope(scope)
        self._store.set_sync(key, scope_key, json_value(value))  # as the real manager does
        self._manager.drop_memo(key, scope_key)
        return self

    def deactivate(self, name: str, scope: Any = None) -> Self:
        """Deactivate ``name`` (set to ``False``) for ``scope``."""
        return self.activate(name, scope=scope, value=False)

    def set_value(self, name: str, value: Any, scope: Any = None) -> Self:
        """Set a rich variant value for ``(name, scope)``."""
        return self.activate(name, scope=scope, value=value)

    def forget(self, name: str, scope: Any = None) -> Self:
        """Remove any stored value for ``(name, scope)``."""
        key = validate_feature_name(name)
        scope_key = serialize_scope(scope)
        self._store.delete_sync(key, scope_key)
        self._manager.drop_memo(key, scope_key)
        return self

    def activate_for_everyone(self, name: str, value: Any = True) -> Self:
        """Set ``value`` on every scope that already has a stored value for ``name``."""
        key = validate_feature_name(name)
        self._store.update_all_sync(key, json_value(value))
        self._manager.drop_memos({key})
        return self

    def override(self, name: str, value: Any) -> Self:
        """Give every check of ``name`` this value, whatever its rule says or is stored."""
        key = self._manager.overridable(name)
        self._store.set_sync(OVERRIDES, key, json_value(value))
        self._manager.drop_memos({key})
        return self

    def clear_override(self, name: str) -> Self:
        """Let the definition and the stored values of ``name`` decide again."""
        key = validate_feature_name(name)
        self._store.delete_sync(OVERRIDES, key)
        self._manager.drop_memos({key})
        return self

    def _resolve_sync_value(self, name: str, scope: Any) -> tuple[str, str, Any]:
        key = validate_feature_name(name)
        scope_key = serialize_scope(scope)
        for pair in ((OVERRIDES, key), (key, scope_key)):
            found, stored = self._store.peek(*pair)
            if found:
                return key, scope_key, stored
        defs = self._manager.definitions_snapshot()
        if key not in defs:
            return key, scope_key, False
        defn = defs[key]
        if isinstance(defn, bool):
            return key, scope_key, defn
        raw = defn(scope)
        if inspect.isawaitable(raw):
            close_fn = getattr(raw, "close", None)
            if callable(close_fn):
                close_fn()
            raise AssertionError(
                f"Feature {key!r} uses an async resolver and has not been evaluated "
                f"for scope {scope_key!r} yet."
            )
        return key, scope_key, json_value(raw)

    def _matching_checks(
        self, name: str, scope: Any = _UNSET
    ) -> tuple[str, str | None, list[tuple[str, str, Any]]]:
        key = validate_feature_name(name)
        wanted_scope = None if scope is _UNSET else serialize_scope(scope)
        matches = [
            entry
            for entry in self.checked
            if entry[0] == key and (wanted_scope is None or entry[1] == wanted_scope)
        ]
        return key, wanted_scope, matches

    def assert_checked(
        self,
        name: str,
        *,
        scope: Any = _UNSET,
        times: int | None = None,
    ) -> list[tuple[str, str, Any]]:
        """Assert ``name`` was evaluated (optionally for ``scope`` and exact ``times``)."""
        key, wanted_scope, matches = self._matching_checks(name, scope)
        scope_msg = f" for scope {wanted_scope!r}" if wanted_scope is not None else ""
        if times is None and not matches:
            raise AssertionError(
                f"Expected feature {key!r}{scope_msg} to be checked; recorded: {self.checked!r}"
            )
        if times is not None and len(matches) != times:
            raise AssertionError(
                f"Expected feature {key!r}{scope_msg} to be checked {times} time(s), "
                f"got {len(matches)}."
            )
        return matches

    def assert_not_checked(self, name: str, *, scope: Any = _UNSET) -> None:
        """Assert ``name`` was not evaluated (optionally for ``scope``)."""
        key, wanted_scope, matches = self._matching_checks(name, scope)
        if matches:
            scope_msg = f" for scope {wanted_scope!r}" if wanted_scope is not None else ""
            raise AssertionError(f"Unexpected check of feature {key!r}{scope_msg}: {matches!r}")

    def assert_active(self, name: str, scope: Any = None) -> None:
        """Assert ``name`` is active (truthy) for ``scope``."""
        key, scope_key, val = self._resolve_sync_value(name, scope)
        if not bool(val):
            raise AssertionError(
                f"Expected feature {key!r} for scope {scope_key!r} to be active, got {val!r}."
            )

    def assert_inactive(self, name: str, scope: Any = None) -> None:
        """Assert ``name`` is inactive (falsy) for ``scope``."""
        key, scope_key, val = self._resolve_sync_value(name, scope)
        if bool(val):
            raise AssertionError(
                f"Expected feature {key!r} for scope {scope_key!r} to be inactive, got {val!r}."
            )


def fake_features(app_or_client: Any) -> FeatureFake:
    """Return a FeatureFake for an App or TestClient (use as ``with``/``async with``)."""
    return track(app_or_client, FeatureFake(app_or_client), "fake_features")
