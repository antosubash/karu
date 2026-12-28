"""Regression: timed-out or cancelled processes must not leak pipe transports.

When a run timed out and the stdout/stderr readers did not reach EOF within the grace
period (a grandchild still holding the pipe, or simply a loaded machine), the runner
cancelled the readers but never closed the subprocess transport. The pipe file
descriptors then stayed open until garbage collection, where ``ResourceWarning`` fired
inside whichever unrelated test happened to be running.

A second path leaked before the runner's own cleanup was reached: cancelling a run while
``asyncio.create_subprocess_*`` was still connecting the child's pipes (a ``process.pool``
sibling failing fast). CPython then closes the transport, but a pipe connected after that
close is never closed. The spawn is now shielded, and the runner cleans up the child itself.
"""

from __future__ import annotations

import asyncio
import gc
import os
import shutil
import sys
import time
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

import pytest

from karu.process import PendingProcess, ProcessTimeoutError
from karu.process.handle import _spawn_atomically

pytestmark = pytest.mark.skipif(
    os.name != "posix" or shutil.which("setsid") is None,
    reason="needs POSIX process groups and setsid",
)


@contextmanager
def _capture_unraisable() -> Generator[list[str]]:
    seen: list[str] = []
    previous = sys.unraisablehook

    def hook(unraisable: Any) -> None:
        seen.append(f"{unraisable.exc_type.__name__}: {unraisable.exc_value}")

    sys.unraisablehook = hook
    try:
        yield seen
    finally:
        sys.unraisablehook = previous


async def test_timeout_with_escaped_grandchild_closes_pipe_transports() -> None:
    # `sleep 10` is killed with the process group; `setsid sleep 2` escapes the group and keeps
    # stdout/stderr open, so the readers cannot reach EOF within the grace period.
    with _capture_unraisable() as seen:
        with pytest.raises(ProcessTimeoutError):
            await PendingProcess().timeout(0.2).shell("setsid sleep 2 & sleep 10")
        gc.collect()
        await asyncio.sleep(0)
        gc.collect()
    leaks = [s for s in seen if "unclosed" in s]
    assert leaks == []


async def test_cancelled_run_closes_pipe_transports() -> None:
    with _capture_unraisable() as seen:
        task = asyncio.create_task(PendingProcess().shell("setsid sleep 2 & sleep 10"))
        await asyncio.sleep(0.2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        gc.collect()
        await asyncio.sleep(0)
        gc.collect()
    leaks = [s for s in seen if "unclosed" in s]
    assert leaks == []


async def test_cancellation_never_lands_inside_the_spawn() -> None:
    release = asyncio.Event()
    spawn_cancelled = False

    async def slow_spawn() -> asyncio.subprocess.Process:
        nonlocal spawn_cancelled
        try:
            await release.wait()
        except asyncio.CancelledError:
            spawn_cancelled = True
            raise
        return await asyncio.create_subprocess_exec(
            "sleep", "10", stdout=asyncio.subprocess.PIPE, start_new_session=True
        )

    task = asyncio.create_task(_spawn_atomically(slow_spawn()))
    await asyncio.sleep(0)
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()  # still waiting for the spawn to finish, not abandoning it
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert spawn_cancelled is False


async def test_cancel_during_spawn_at_any_point_leaks_nothing(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / "ran"
    spawned: list[asyncio.subprocess.Process] = []
    spawn_raw = PendingProcess._spawn_raw

    async def track(
        self: PendingProcess, command: str | tuple[str, ...], *, capture: bool
    ) -> asyncio.subprocess.Process:
        proc = await spawn_raw(self, command, capture=capture)
        spawned.append(proc)
        return proc

    monkeypatch.setattr(PendingProcess, "_spawn_raw", track)
    with _capture_unraisable() as seen:
        for offset in range(30):
            task = asyncio.create_task(PendingProcess().shell(f"sleep 60 && touch {marker}"))
            for _ in range(offset):
                await asyncio.sleep(0)
            task.cancel()
            (outcome,) = await asyncio.gather(task, return_exceptions=True)
            assert isinstance(outcome, asyncio.CancelledError), f"offset={offset}: {outcome!r}"
            pending = [t for t in asyncio.all_tasks() if "_connect_pipes" in repr(t)]
            assert pending == []
        gc.collect()
        await asyncio.sleep(0)
        gc.collect()
    assert [s for s in seen if "unclosed" in s] == []
    assert spawned, "expected at least one subprocess to spawn across the cancellation offsets"
    # Every spawned child was killed by signal, and its entire process group is gone.
    for proc in spawned:
        assert proc.returncode is not None and proc.returncode < 0, (
            f"pid={proc.pid} ended with {proc.returncode}"
        )
    alive = {proc.pid for proc in spawned}
    deadline = time.monotonic() + 1.0
    while alive and time.monotonic() < deadline:
        for pid in list(alive):
            try:
                os.killpg(pid, 0)
            except ProcessLookupError:
                alive.discard(pid)
        if alive:
            await asyncio.sleep(0.01)
    assert alive == set(), f"process groups still alive after cancellation: {sorted(alive)}"
    assert not marker.exists()
