"""``PulsePackage``: services, query listener, jobs, tick, schedule, commands, error shape."""

from __future__ import annotations

from karu import Registrar, builder
from pulse.commands import CreateKeyCommand, PruneCommand, RollupCommand
from pulse.errors import api_errors
from pulse.hub import LiveHub
from pulse.jobs import DeliverWebhook
from pulse.schedule import define_schedule
from pulse.settings import PulseSettings
from pulse.telemetry import RoutingStats
from pulse.ticks import rollups_tick

__all__ = ["PulsePackage"]


class PulsePackage:
    """Everything that is not HTTP wiring or configuration of the app skeleton."""

    def __init__(self, settings: PulseSettings) -> None:
        self._settings = settings

    def register(self, r: Registrar) -> None:
        stats = builder(r, RoutingStats)  # auto-registered as a service after registration
        r.services(self._settings, LiveHub())
        r.query_listeners(stats.listener)
        r.jobs(DeliverWebhook)
        if self._settings.ticks_enabled:  # queue workers / schedule:run set PULSE_TICKS=0
            r.ticks(rollups_tick(self._settings))
        r.schedule(define_schedule)
        r.commands(RollupCommand(), CreateKeyCommand(), PruneCommand())
        r.errors(api_errors())
