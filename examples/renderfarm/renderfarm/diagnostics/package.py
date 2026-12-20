"""DiagnosticsPackage: probe jobs, commands and the probe_runs migration (a child Package)."""

from __future__ import annotations

from karu import Registrar
from renderfarm.diagnostics.commands import ProbeCommand, SweepCommand
from renderfarm.diagnostics.jobs import JOBS
from renderfarm.diagnostics.migration import MIGRATION


class DiagnosticsPackage:
    def register(self, r: Registrar) -> None:
        r.jobs(*JOBS)
        r.commands(ProbeCommand(), SweepCommand())
        r.migrations(MIGRATION)
