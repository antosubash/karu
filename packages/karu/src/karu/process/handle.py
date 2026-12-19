"""Live subprocess handle and safe termination / stdin helpers."""

from __future__ import annotations

import asyncio
import contextlib

from karu.process.result import Result

__all__ = ["RunningProcess"]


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
            with contextlib.suppress(ProcessLookupError):
                self._proc.terminate()

    def kill(self) -> None:
        if self._proc is not None and self._proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self._proc.kill()

    def signal(self, sig: int) -> None:
        if self._proc is not None and self._proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self._proc.send_signal(sig)


async def _terminate_and_reap(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    try:
        proc.terminate()
    except ProcessLookupError:
        await proc.wait()
        return
    try:
        await asyncio.wait_for(proc.wait(), timeout=0.5)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()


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
