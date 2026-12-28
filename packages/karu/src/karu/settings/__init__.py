"""Runtime-editable application settings with per-UnitScope memoization."""

from __future__ import annotations

from typing import Any, overload

from karu._internal.scope import require_app
from karu.settings.builtin import builtin_settings
from karu.settings.commands import SettingsListCommand, SettingsResetCommand, SettingsSetCommand
from karu.settings.manager import _UNSET, SettingsManager
from karu.settings.store import (
    DatabaseSettingsStore,
    MemorySettingsStore,
    create_settings_table,
    settings_migration,
)
from karu.settings.types import (
    Setting,
    SettingStore,
    parse_setting_input,
    validate_setting_key,
    validate_setting_value,
)

__all__ = [
    "DatabaseSettingsStore",
    "MemorySettingsStore",
    "Setting",
    "SettingStore",
    "SettingsListCommand",
    "SettingsManager",
    "SettingsResetCommand",
    "SettingsSetCommand",
    "all",
    "builtin_settings",
    "create_settings_table",
    "flush_cache",
    "get",
    "overrides",
    "parse_setting_input",
    "reset",
    "set",
    "settings_migration",
    "validate_setting_key",
    "validate_setting_value",
]


def _manager(fn_name: str) -> SettingsManager:
    return require_app(fn_name).settings


@overload
async def get[T](key: Setting[T], default: T = ...) -> T: ...


@overload
async def get(key: str, default: Any = _UNSET) -> Any: ...


async def get(key: str | Setting[Any], default: Any = _UNSET) -> Any:
    """Return the current value of runtime setting ``key`` on the active App."""
    return await _manager("karu.settings.get()").get(key, default=default)


async def all() -> dict[str, Any]:
    """Return ``{key: value}`` for every defined runtime setting on the active App."""
    return await _manager("karu.settings.all()").all()


async def overrides() -> dict[str, Any]:
    """Return ``{key: value}`` for defined settings that have a stored override."""
    return await _manager("karu.settings.overrides()").overrides()


@overload
async def set[T](key: Setting[T], value: T) -> T: ...


@overload
async def set(key: str, value: Any) -> Any: ...


async def set(key: str | Setting[Any], value: Any) -> Any:
    """Validate and persist a runtime override for ``key`` on the active App."""
    return await _manager("karu.settings.set()").set(key, value)


async def reset(key: str | Setting[Any]) -> None:
    """Remove any stored override for ``key`` so it returns to its default."""
    await _manager("karu.settings.reset()").reset(key)


def flush_cache() -> None:
    """Clear both the active UnitScope's memo and the App's settings TTL snapshot."""
    _manager("karu.settings.flush_cache()").flush_cache()
