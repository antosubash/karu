"""Console commands for Karu scoped feature flags."""

from __future__ import annotations

from karu._internal.scope import get_attr_without_masking
from karu.console._args import positional_args
from karu.console.command import ConsoleContext

__all__ = ["FeaturePurgeCommand"]


class FeaturePurgeCommand:
    """Purge stored feature flag values (all or specified feature names)."""

    name = "feature:purge"
    description = "Purge stored feature flag values from the configured store."
    usage = "feature:purge [names...]"

    async def handle(self, c: ConsoleContext) -> int:
        features = get_attr_without_masking(c.app, "features") if c.app is not None else None
        if features is None:
            c.error("Feature manager is not configured on this app.")
            return 1
        names = positional_args(c.args)
        if names:
            count = await features.purge(names)
            c.info(f"Purged {count} stored feature value(s) for: {', '.join(names)}.")
        else:
            count = await features.purge()
            c.info(f"Purged {count} stored feature value(s).")
        return 0
