"""SettingsFake: swap an App's SettingsManager for an in-memory recording fake in tests."""

from __future__ import annotations

from typing import Any, Self, overload

from karu.settings.manager import SettingsManager
from karu.settings.store import MemorySettingsStore
from karu.settings.types import Setting, resolve_setting_key, validate_setting_value
from karu.testing._fakes import InstalledFake, track

__all__ = ["SettingsFake", "fake_settings"]


class SettingsFake(InstalledFake):
    """Swap ``app.settings`` with a fresh in-memory recording ``SettingsManager``."""

    reads = ("reads_log",)

    def __init__(self, app_or_client: Any) -> None:
        self._app = getattr(app_or_client, "app", app_or_client)
        self._store = MemorySettingsStore()
        self._reads: list[tuple[str, Any]] = []
        existing_defs = self._app.settings.definitions_snapshot()
        self._manager = SettingsManager(
            store=self._store,
            definitions=existing_defs,
            on_read=self._record_read,
            cache_ttl=0,
        )
        super().__init__(self._app.swap_settings, self._manager)

    @property
    def reads_log(self) -> list[tuple[str, Any]]:
        """``(key, value)`` for every setting read."""
        return self._reads

    def _record_read(self, key: str, value: Any) -> None:
        self._reads.append((key, value))

    @property
    def manager(self) -> SettingsManager:
        return self._manager

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._manager.flush_cache()
        super().__exit__(exc_type, exc, tb)

    def define(self, setting: Setting[Any], *, overwrite: bool = True) -> Self:
        """Define or replace a setting definition on this fake."""
        self._manager.define(setting, overwrite=overwrite)
        return self

    @overload
    def set[T](self, key: Setting[T], value: T) -> Self: ...

    @overload
    def set(self, key: str, value: Any) -> Self: ...

    def set(self, key: str | Setting[Any], value: Any) -> Self:
        """Synchronously set a validated override for ``key`` on this fake."""
        cleaned = resolve_setting_key(key)
        defn = self._manager.definition(cleaned)
        if defn is None:
            raise KeyError(f"Can't set {cleaned!r}: the app defines no such setting.")
        normalized = validate_setting_value(defn, value)
        self._store.set_sync(cleaned, normalized)
        self._manager.drop_memo(cleaned)
        return self

    def reset(self, key: str | Setting[Any]) -> Self:
        """Synchronously remove any stored override for ``key``."""
        cleaned = resolve_setting_key(key)
        self._store.delete_sync(cleaned)
        self._manager.drop_memo(cleaned)
        return self

    def assert_read(
        self, key: str | Setting[Any], *, times: int | None = None
    ) -> list[tuple[str, Any]]:
        """Assert ``key`` was read (optionally an exact number of times)."""
        cleaned = resolve_setting_key(key)
        matches = [entry for entry in self._reads if entry[0] == cleaned]
        if times is None and not matches:
            raise AssertionError(
                f"Expected setting {cleaned!r} to be read; recorded: {self._reads!r}"
            )
        if times is not None and len(matches) != times:
            raise AssertionError(
                f"Expected setting {cleaned!r} to be read {times} time(s), got {len(matches)}."
            )
        return matches

    @overload
    def assert_value[T](self, key: Setting[T], expected: T) -> None: ...

    @overload
    def assert_value(self, key: str, expected: Any) -> None: ...

    def assert_value(self, key: str | Setting[Any], expected: Any) -> None:
        """Assert the current effective value of ``key`` equals ``expected``."""
        cleaned = resolve_setting_key(key)
        found, stored = self._store.peek(cleaned)
        if found:
            actual = stored
        else:
            defn = self._manager.definition(cleaned)
            if defn is None:
                raise AssertionError(f"Unknown setting {cleaned!r}.")
            actual = defn.default
        if actual != expected:
            raise AssertionError(
                f"Expected setting {cleaned!r} to equal {expected!r}, got {actual!r}."
            )


def fake_settings(app_or_client: Any) -> SettingsFake:
    """Return a SettingsFake for an App or TestClient (use as ``with``/``async with``)."""
    return track(app_or_client, SettingsFake(app_or_client), "fake_settings")
