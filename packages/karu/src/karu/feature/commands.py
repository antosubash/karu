"""Console commands for Karu scoped feature flags."""

from __future__ import annotations

import click

from karu.console.command import ConsoleContext
from karu.feature.manager import FeatureManager
from karu.feature.store import MemoryFeatureStore

__all__ = ["FeatureOverrideCommand", "FeaturePurgeCommand", "FeatureResetCommand"]


def _shared_features(c: ConsoleContext) -> FeatureManager | None:
    """The app's flags, or None when a change made here could not reach the running app."""
    features: FeatureManager = c.require_service("features", "Feature manager")
    if isinstance(features.store, MemoryFeatureStore):
        c.error(
            "This app keeps feature flags in memory, so a command can't change them. "
            "Set FEATURE_STORE=database and add features_migration() to Options.migrations."
        )
        return None
    return features


class FeatureOverrideCommand:
    """Switch a feature flag on or off for everyone, such as during an incident."""

    name = "feature:override"
    description = "Give every check of a feature flag one answer, until feature:reset."
    params = (click.Argument(["name"]), click.Argument(["state"], type=click.Choice(["on", "off"])))

    async def handle(self, c: ConsoleContext) -> int:
        if (features := _shared_features(c)) is None:
            return 1
        name, state = c.params["name"], c.params["state"]
        try:
            await features.override(name, state == "on")
        except ValueError as exc:
            c.error(str(exc))
            return 1
        c.info(f"Feature {name!r} is now {state} for everyone.")
        return 0


class FeatureResetCommand:
    """Remove the override of a feature flag."""

    name = "feature:reset"
    description = "Let a feature flag's definition and stored values decide again."
    params = (click.Argument(["name"]),)

    async def handle(self, c: ConsoleContext) -> int:
        if (features := _shared_features(c)) is None:
            return 1
        name = c.params["name"]
        try:
            await features.clear_override(features.overridable(name))
        except ValueError as exc:
            c.error(str(exc))
            return 1
        c.info(f"Feature {name!r} is no longer overridden.")
        return 0


class FeaturePurgeCommand:
    """Purge stored feature flag values (all or specified feature names)."""

    name = "feature:purge"
    description = "Purge stored feature flag values from the configured store."
    params = (click.Argument(["names"], nargs=-1),)

    async def handle(self, c: ConsoleContext) -> int:
        features = c.require_service("features", "Feature manager")
        names = c.params["names"]
        if names:
            count = await features.purge(names)
            c.info(f"Purged {count} stored feature value(s) for: {', '.join(names)}.")
        else:
            count = await features.purge()
            c.info(f"Purged {count} stored feature value(s).")
        return 0
