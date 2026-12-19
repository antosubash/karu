"""Top-level convenience functions for ``karu.process``."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

from karu.process.result import Result
from karu.process.runner import PendingProcess, RunningProcess

__all__ = [
    "env",
    "idle_timeout",
    "input",
    "path",
    "quietly",
    "run",
    "shell",
    "start",
    "start_shell",
    "timeout",
]


def path(cwd: str | Path) -> PendingProcess:
    return PendingProcess().path(cwd)


def timeout(seconds: float | None) -> PendingProcess:
    return PendingProcess().timeout(seconds)


def idle_timeout(seconds: float | None) -> PendingProcess:
    return PendingProcess().idle_timeout(seconds)


def env(mapping: Mapping[str, str]) -> PendingProcess:
    return PendingProcess().env(mapping)


def input(data: str | bytes) -> PendingProcess:
    return PendingProcess().input(data)


def quietly(flag: bool = True) -> PendingProcess:
    return PendingProcess().quietly(flag)


async def run(args: Sequence[str]) -> Result:
    return await PendingProcess().run(args)


async def shell(cmd: str) -> Result:
    return await PendingProcess().shell(cmd)


async def start(args: Sequence[str]) -> RunningProcess:
    return await PendingProcess().start(args)


async def start_shell(cmd: str) -> RunningProcess:
    return await PendingProcess().start_shell(cmd)
