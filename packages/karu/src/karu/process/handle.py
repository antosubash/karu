"""Live subprocess handle and safe termination / stdin helpers."""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
from collections.abc import Coroutine
from typing import Any

from karu.process.result import Result

__all__ = ["RunningProcess"]


def _signal_process_group(proc: asyncio.subprocess.Process, sig: int) -> None:
    """Send ``sig`` to ``proc``'s process group on POSIX, or ``proc`` otherwise."""
    if os.name == "posix":
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, sig)
        return
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            proc.send_signal(sig)


class RunningProcess:
    """Handle to a live ``asyncio.subprocess.Process``."""

    __slots__ = ("_fake_result", "_proc")

    def __init__(
        self,
        proc: asyncio.subprocess.Process | None,
        *,
        fake_result: Result | None = None,
    ) -> None:
        self._proc = proc
        self._fake_result = fake_result

    @property
    def pid(self) -> int:
        return 0 if self._proc is None else self._proc.pid

    def running(self) -> bool:
        return False if self._proc is None else self._proc.returncode is None

    async def wait(self) -> int:
        if self._proc is None:
            return self._fake_result.returncode if self._fake_result is not None else 0
        return await self._proc.wait()

    def terminate(self) -> None:
        if self._proc is not None and self._proc.returncode is None:
            if os.name == "posix":
                _signal_process_group(self._proc, signal.SIGTERM)
            else:
                with contextlib.suppress(ProcessLookupError):
                    self._proc.terminate()

    def kill(self) -> None:
        if self._proc is not None and self._proc.returncode is None:
            if os.name == "posix":
                _signal_process_group(self._proc, signal.SIGKILL)
            else:
                with contextlib.suppress(ProcessLookupError):
                    self._proc.kill()

    def signal(self, sig: int) -> None:
        if self._proc is not None and self._proc.returncode is None:
            _signal_process_group(self._proc, sig)


async def _terminate_and_reap(proc: asyncio.subprocess.Process) -> None:
    if os.name == "posix":
        _signal_process_group(proc, signal.SIGTERM)
    elif proc.returncode is None:
        try:
            proc.terminate()
        except ProcessLookupError:
            await proc.wait()
            return
    try:
        await asyncio.wait_for(proc.wait(), timeout=0.5)
    except TimeoutError:
        if os.name == "posix":
            _signal_process_group(proc, signal.SIGKILL)
        else:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
        await proc.wait()


def _close_transport(proc: asyncio.subprocess.Process) -> None:
    """Close the subprocess transport and its stdin/stdout/stderr pipes.

    asyncio only closes the transport once the child has exited AND every pipe reached EOF.
    After a timeout or cancellation the readers may be cancelled before EOF (a grandchild can
    still hold the pipe), so the pipe file descriptors would stay open until garbage
    collection. ``asyncio.subprocess.Process`` exposes no public close, hence ``_transport``.
    Closing is idempotent.
    """
    transport = getattr(proc, "_transport", None)
    if transport is not None and not transport.is_closing():
        transport.close()


async def _spawn_atomically(
    spawn_coro: Coroutine[Any, Any, asyncio.subprocess.Process],
) -> asyncio.subprocess.Process:
    """Spawn a subprocess so that a cancellation never lands inside ``create_subprocess_*``.

    When CPython's spawn is cancelled while the child's pipes are still being
    connected, it closes the transport, and a pipe connected after that close is
    never closed (an ``unclosed transport`` ResourceWarning at GC). Shielding the
    spawn lets it finish. On cancellation the child is then killed, reaped and
    closed here before the ``CancelledError`` propagates.
    """
    spawn = asyncio.ensure_future(spawn_coro)
    try:
        return await asyncio.shield(spawn)
    except asyncio.CancelledError:
        await asyncio.wait([spawn])
        if not spawn.cancelled() and spawn.exception() is None:
            proc = spawn.result()
            await _terminate_and_reap(proc)
            _close_transport(proc)
        raise


def _kill_process_group(proc: asyncio.subprocess.Process) -> None:
    if os.name == "posix":
        _signal_process_group(proc, signal.SIGKILL)
    elif proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()


async def _write_stdin(stream: asyncio.StreamWriter | None, data: bytes | None) -> None:
    if stream is None:
        return
    try:
        if data:
            stream.write(data)
            await stream.drain()
    except (BrokenPipeError, ConnectionResetError):
        pass
    finally:
        try:
            stream.close()
            await stream.wait_closed()
        except (BrokenPipeError, ConnectionResetError):
            pass
