"""Immutable fluent async subprocess runner with timeout and idle-timeout enforcement."""

from __future__ import annotations

import asyncio
import codecs
import os
import shlex
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Self

from karu._internal.fakes import active_process_fake
from karu.process.errors import ProcessTimeoutError
from karu.process.handle import (
    RunningProcess,
    _close_transport,
    _kill_process_group,
    _spawn_atomically,
    _terminate_and_reap,
    _write_stdin,
)
from karu.process.result import Result

__all__ = ["OutputCallback", "PendingProcess", "RunningProcess"]

type OutputCallback = Callable[[str], Any]


SCALAR_SEQ_TYPES = (str, bytes, bytearray, memoryview)


def _coerce_argv(args: Sequence[str], method: str) -> tuple[str, ...]:
    if isinstance(args, SCALAR_SEQ_TYPES):
        raise TypeError(
            f"{method}() expects a sequence of argv strings, not a bare "
            "str/bytes/bytearray/memoryview; pass [cmd] or use shell()."
        )
    return tuple(args)


def _short_command(cmd_repr: str | tuple[str, ...], limit: int = 200) -> str:
    text = cmd_repr if isinstance(cmd_repr, str) else shlex.join(cmd_repr)
    return text if len(text) <= limit else text[: limit - 1] + "…"


@dataclass(frozen=True, slots=True)
class PendingProcess:
    """Immutable configuration builder for executing OS subprocesses."""

    _cwd: str | Path | None = None
    _timeout: float | None = None
    _idle_timeout: float | None = None
    _env: tuple[tuple[str, str], ...] = field(default=(), repr=False)
    _input: bytes | None = field(default=None, repr=False)
    _quietly: bool = False
    _on_stdout: OutputCallback | None = None
    _on_stderr: OutputCallback | None = None

    def path(self, cwd: str | Path) -> Self:
        return replace(self, _cwd=cwd)

    def timeout(self, seconds: float | None) -> Self:
        return replace(self, _timeout=seconds)

    def idle_timeout(self, seconds: float | None) -> Self:
        return replace(self, _idle_timeout=seconds)

    def env(self, mapping: Mapping[str, str]) -> Self:
        merged = dict(self._env)
        for key, value in mapping.items():
            merged[str(key)] = str(value)
        return replace(self, _env=tuple(merged.items()))

    def input(self, data: str | bytes) -> Self:
        payload = data.encode("utf-8") if isinstance(data, str) else data
        return replace(self, _input=payload)

    def quietly(self, flag: bool = True) -> Self:
        return replace(self, _quietly=flag)

    def on_stdout(self, cb: OutputCallback) -> Self:
        return replace(self, _on_stdout=cb)

    def on_stderr(self, cb: OutputCallback) -> Self:
        return replace(self, _on_stderr=cb)

    def _build_env(self) -> dict[str, str] | None:
        if not self._env:
            return None
        merged = dict(os.environ)
        merged.update(dict(self._env))
        return merged

    async def _spawn(
        self,
        *,
        args: Sequence[str] | None = None,
        cmd: str | None = None,
        capture: bool,
    ) -> asyncio.subprocess.Process:
        return await _spawn_atomically(self._spawn_raw(args=args, cmd=cmd, capture=capture))

    async def _spawn_raw(
        self,
        *,
        args: Sequence[str] | None = None,
        cmd: str | None = None,
        capture: bool,
    ) -> asyncio.subprocess.Process:
        stdin_mode = (
            asyncio.subprocess.PIPE if self._input is not None else asyncio.subprocess.DEVNULL
        )
        out_mode = asyncio.subprocess.PIPE if capture else asyncio.subprocess.DEVNULL
        cwd = os.fspath(self._cwd) if self._cwd is not None else None
        env_map = self._build_env()
        session_kwargs: dict[str, Any] = {"start_new_session": True} if os.name == "posix" else {}
        if cmd is not None:
            return await asyncio.create_subprocess_shell(
                cmd,
                stdin=stdin_mode,
                stdout=out_mode,
                stderr=out_mode,
                cwd=cwd,
                env=env_map,
                **session_kwargs,
            )
        exec_args = tuple(args) if args is not None else ()
        return await asyncio.create_subprocess_exec(
            *exec_args,
            stdin=stdin_mode,
            stdout=out_mode,
            stderr=out_mode,
            cwd=cwd,
            env=env_map,
            **session_kwargs,
        )

    async def _execute(
        self,
        cmd_repr: str | tuple[str, ...],
        cmd_text: str,
        *,
        args: Sequence[str] | None = None,
        cmd: str | None = None,
    ) -> Result:
        fake = active_process_fake()
        if fake is not None:
            return fake.handle(cmd_text, cmd_repr=cmd_repr)

        start_ns = time.monotonic_ns()
        loop = asyncio.get_running_loop()
        proc = await self._spawn(args=args, cmd=cmd, capture=True)
        out_chunks: list[str] = []
        err_chunks: list[str] = []
        last_activity = loop.time()
        timeout_reason: str | None = None

        async def _read_stream(
            stream: asyncio.StreamReader | None,
            chunks: list[str],
            callback: OutputCallback | None,
        ) -> None:
            nonlocal last_activity
            if stream is None:
                return
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            while True:
                raw = await stream.read(4096)
                if raw:
                    last_activity = loop.time()
                text = decoder.decode(raw, final=not raw)
                if text:
                    chunks.append(text)
                    if callback is not None:
                        callback(text)
                if not raw:
                    break

        on_stdout = None if self._quietly else self._on_stdout
        on_stderr = None if self._quietly else self._on_stderr
        stdin_task = asyncio.create_task(_write_stdin(proc.stdin, self._input))
        stdout_task = asyncio.create_task(_read_stream(proc.stdout, out_chunks, on_stdout))
        stderr_task = asyncio.create_task(_read_stream(proc.stderr, err_chunks, on_stderr))
        wait_task = asyncio.create_task(proc.wait())
        tasks = [stdin_task, stdout_task, stderr_task, wait_task]

        async def _watchdog() -> None:
            nonlocal timeout_reason
            deadline = (loop.time() + self._timeout) if self._timeout is not None else None
            while proc.returncode is None:
                now = loop.time()
                if deadline is not None and now >= deadline:
                    timeout_reason = f"Process exceeded timeout of {self._timeout}s."
                    await _terminate_and_reap(proc)
                    return
                if self._idle_timeout is not None and (now - last_activity) >= self._idle_timeout:
                    timeout_reason = f"Process exceeded idle timeout of {self._idle_timeout}s."
                    await _terminate_and_reap(proc)
                    return
                waits: list[float] = [0.05]
                if deadline is not None:
                    waits.append(max(0.001, deadline - now))
                if self._idle_timeout is not None:
                    waits.append(max(0.001, self._idle_timeout - (now - last_activity)))
                await asyncio.sleep(min(waits))

        watchdog_task: asyncio.Task[None] | None = None
        if self._timeout is not None or self._idle_timeout is not None:
            watchdog_task = asyncio.create_task(_watchdog())

        try:
            await asyncio.wait_for(asyncio.shield(wait_task), timeout=None)
            io_tasks = (stdin_task, stdout_task, stderr_task)
            if timeout_reason is not None:
                try:
                    await asyncio.wait_for(
                        asyncio.gather(*io_tasks),
                        timeout=0.5,
                    )
                except TimeoutError:
                    _kill_process_group(proc)
                    for task in io_tasks:
                        task.cancel()
                    await asyncio.gather(*io_tasks, return_exceptions=True)
            else:
                await asyncio.gather(*io_tasks)
        except BaseException:
            await _terminate_and_reap(proc)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        finally:
            if watchdog_task is not None:
                watchdog_task.cancel()
                await asyncio.gather(watchdog_task, return_exceptions=True)
            _close_transport(proc)

        duration_ms = (time.monotonic_ns() - start_ns) / 1_000_000.0
        result = Result(
            command=cmd_repr,
            returncode=proc.returncode if proc.returncode is not None else -1,
            stdout="".join(out_chunks),
            stderr="".join(err_chunks),
            duration_ms=duration_ms,
        )
        if timeout_reason is not None:
            raise ProcessTimeoutError(
                result, f"{timeout_reason} Command: {_short_command(cmd_repr)}"
            )
        return result

    async def run(self, args: Sequence[str]) -> Result:
        cmd_tuple = _coerce_argv(args, "run")
        return await self._execute(cmd_tuple, shlex.join(cmd_tuple), args=cmd_tuple)

    async def shell(self, cmd: str) -> Result:
        return await self._execute(cmd, cmd, cmd=cmd)

    async def _start(
        self,
        cmd_repr: str | tuple[str, ...],
        cmd_text: str,
        *,
        args: Sequence[str] | None = None,
        cmd: str | None = None,
    ) -> RunningProcess:
        if self._timeout is not None or self._idle_timeout is not None:
            raise ValueError(
                "start() / start_shell() do not support timeout or idle_timeout; "
                "use run() or shell() for supervised execution."
            )
        if self._input is not None:
            raise ValueError(
                "start() / start_shell() do not support input(); "
                "use run() or shell() to pipe stdin."
            )
        fake = active_process_fake()
        if fake is not None:
            return RunningProcess(None, fake_result=fake.handle(cmd_text, cmd_repr=cmd_repr))
        proc = await self._spawn(args=args, cmd=cmd, capture=False)
        return RunningProcess(proc)

    async def start(self, args: Sequence[str]) -> RunningProcess:
        cmd_tuple = _coerce_argv(args, "start")
        return await self._start(cmd_tuple, shlex.join(cmd_tuple), args=cmd_tuple)

    async def start_shell(self, cmd: str) -> RunningProcess:
        return await self._start(cmd, cmd, cmd=cmd)
