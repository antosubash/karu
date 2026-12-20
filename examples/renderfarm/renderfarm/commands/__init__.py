"""Console commands for the Render Farm app (diagnostics live in ``renderfarm.diagnostics``)."""

from renderfarm.commands.demo import DemoCommand
from renderfarm.commands.stats import StatsCommand

COMMANDS = (StatsCommand(), DemoCommand())

__all__ = ["COMMANDS", "DemoCommand", "StatsCommand"]
