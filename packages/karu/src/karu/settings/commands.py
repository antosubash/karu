"""Console commands for Karu runtime settings."""

from __future__ import annotations

import click

from karu.console.command import ConsoleContext
from karu.settings.manager import SettingsManager
from karu.settings.store import MemorySettingsStore
from karu.settings.types import parse_setting_input

__all__ = ["SettingsListCommand", "SettingsResetCommand", "SettingsSetCommand"]


def _shared_settings(c: ConsoleContext) -> SettingsManager | None:
    """Return the app's settings manager, or None if it is in-memory only."""
    manager: SettingsManager = c.require_service("settings", "Settings manager")
    if isinstance(manager.store, MemorySettingsStore):
        c.error(
            "This app keeps settings in memory, so a command can't change them. "
            "Set SETTINGS_STORE=database and add settings_migration() to Options.migrations."
        )
        return None
    return manager


class SettingsListCommand:
    """List all registered runtime settings with their current and default values."""

    name = "settings:list"
    description = "List all registered runtime settings and their current values."

    async def handle(self, c: ConsoleContext) -> int:
        manager: SettingsManager = c.require_service("settings", "Settings manager")
        overrides = await manager.overrides()
        defs = manager.definitions_snapshot()
        rows: list[tuple[str, str, str, str]] = []
        for key in sorted(defs):
            defn = defs[key]
            val = overrides.get(key, defn.default)
            shown = "***" if defn.secret and val else str(val)
            default_shown = "***" if defn.secret and defn.default else str(defn.default)
            source = "override" if key in overrides else "default"
            rows.append((key, shown, default_shown, source))
        c.table(("Key", "Value", "Default", "Source"), rows, title="Runtime Settings")
        return 0


class SettingsSetCommand:
    """Set a runtime setting override."""

    name = "settings:set"
    description = "Set a runtime setting value in the configured settings store."
    params = (click.Argument(["key"]), click.Argument(["value"]))

    async def handle(self, c: ConsoleContext) -> int:
        if (manager := _shared_settings(c)) is None:
            return 1
        key: str = c.params["key"]
        raw: str = c.params["value"]
        try:
            defn = manager.definition(key)
            if defn is None:
                c.error(f"Unknown setting: {key!r}.")
                return 1
            parsed = parse_setting_input(defn, raw)
            await manager.set(key, parsed)
        except (KeyError, ValueError) as exc:
            c.error(str(exc))
            return 1
        shown = "***" if defn.secret else repr(parsed)
        c.info(f"Setting {key!r} is now {shown}.")
        return 0


class SettingsResetCommand:
    """Reset a runtime setting back to its default value."""

    name = "settings:reset"
    description = "Remove a stored override so a setting returns to its default."
    params = (click.Argument(["key"]),)

    async def handle(self, c: ConsoleContext) -> int:
        if (manager := _shared_settings(c)) is None:
            return 1
        key: str = c.params["key"]
        try:
            await manager.reset(key)
        except (KeyError, ValueError) as exc:
            c.error(str(exc))
            return 1
        c.info(f"Setting {key!r} reset to its default.")
        return 0
