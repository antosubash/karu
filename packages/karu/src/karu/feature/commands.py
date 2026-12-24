"""Console commands for Karu scoped feature flags."""

from __future__ import annotations

import click

from karu.console.command import ConsoleContext

__all__ = ["FeaturePurgeCommand"]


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
