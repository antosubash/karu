"""Diagnostic jobs: one class per queue feature so each can be asserted on in isolation."""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass

from karu import date, db
from karu.queue import RateLimited, WithoutOverlapping, job

_OVERLAP = WithoutOverlapping(
    lambda job_, _env: f"probe:{job_.key}", expires_after=30.0, release_delay=0.05
)
_RATE = RateLimited(
    lambda _job, _env: "probe", max_attempts=3, decay_seconds=3.0, release_delay=0.4
)


async def record(kind: str, key: str, millis: int = 0) -> None:
    started = date.now().timestamp()
    if millis:
        await asyncio.sleep(millis / 1000.0)
    await db.table("probe_runs").insert(
        {
            "kind": kind,
            "key": key,
            "pid": os.getpid(),
            "started_at": started,
            "finished_at": date.now().timestamp(),
        }
    )


@job(name="renderfarm.probe.record", queue="probe", after_commit=False)
@dataclass(slots=True)
class RecordProbe:
    key: str
    ms: int = 0

    async def handle(self) -> None:
        await record("record", self.key, self.ms)


@job(
    name="renderfarm.probe.unique", queue="probe", unique=True, unique_for=60.0, after_commit=False
)
@dataclass(slots=True)
class UniqueProbe:
    key: str
    ms: int = 0

    def unique_id(self) -> str:
        return f"probe-unique:{self.key}"

    async def handle(self) -> None:
        await record("unique", self.key, self.ms)


@job(name="renderfarm.probe.overlap", queue="probe", middleware=(_OVERLAP,), after_commit=False)
@dataclass(slots=True)
class OverlapProbe:
    key: str
    ms: int = 150

    async def handle(self) -> None:
        await record("overlap", self.key, self.ms)


@job(name="renderfarm.probe.rate", queue="probe", middleware=(_RATE,), after_commit=False)
@dataclass(slots=True)
class RateLimitedProbe:
    key: str

    async def handle(self) -> None:
        await record("rate", self.key)


@job(name="renderfarm.probe.fail", queue="probe", tries=2, backoff=(0.1,), after_commit=False)
@dataclass(slots=True)
class FailingProbe:
    key: str

    async def handle(self) -> None:
        await record("fail-attempt", self.key)
        raise RuntimeError(f"probe {self.key} always fails")


@job(name="renderfarm.probe.slow", queue="probe", tries=1, timeout=0.5, after_commit=False)
@dataclass(slots=True)
class SlowProbe:
    key: str
    ms: int = 5000

    async def handle(self) -> None:
        await record("slow", self.key, self.ms)


PROBES = {
    "record": RecordProbe,
    "unique": UniqueProbe,
    "overlap": OverlapProbe,
    "rate": RateLimitedProbe,
    "fail": FailingProbe,
    "slow": SlowProbe,
}
JOBS = tuple(PROBES.values())
