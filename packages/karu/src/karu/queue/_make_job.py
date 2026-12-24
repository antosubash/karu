"""The ``make:job`` console command."""

from __future__ import annotations

from karu.console.command import ConsoleContext
from karu.scaffold._make_base import SimpleMake

__all__ = ["MakeJobCommand"]

_JOB = '''"""Queue job: {name}."""

from __future__ import annotations

from dataclasses import dataclass

from karu.queue import job


@job
@dataclass(slots=True)
class {name}:
    async def handle(self) -> None:
        """Execute the job."""
'''


class MakeJobCommand(SimpleMake):
    """Scaffold a JSON-serializable queue job class under ``app/jobs/``."""

    name = "make:job"
    description = "Create a new queue job class."
    usage = "make:job <Name> [--dir=<path>]"
    directory = "app/jobs"
    registry = "JOBS"

    def render(self, c: ConsoleContext, name: str, snake: str) -> str:
        del c, snake
        return _JOB.format(name=name)

    def hint(self, name: str, snake: str) -> str:
        return f"Register it: Options(jobs=({name},)) (from app.jobs.{snake} import {name})"
