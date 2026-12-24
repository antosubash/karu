"""Immutable fluent async subprocess runner with timeout and idle-timeout enforcement."""

from __future__ import annotations

import asyncio
import codecs
import math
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


class _Activity:
    """When a process last wrote output, on the event loop's clock."""

    __slots__ = ("last",)

    def __init__(self) -> None:
        self.touch()

    def touch(self) -> None:
        self.last = asyncio.get_running_loop().time()


async def _read_stream(
    stream: asyncio.StreamReader | None,
    chunks: list[str],
    callback: OutputCallback | None,
    activity: _Activity,
) -> None:
    if stream is None:
        return
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    while raw := await stream.read(4096):
        activity.touch()
        _emit(decoder.decode(raw), chunks, callback)
    _emit(decoder.decode(b"", final=True), chunks, callback)


def _emit(text: str, chunks: list[str], callback: OutputCallback | None) -> None:
    if text:
        chunks.append(text)
        if callback is not None:
            callback(text)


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

    async def _supervise(
        self, tasks: Sequence[asyncio.Task[Any]], activity: _Activity
    ) -> str | None:
        """Wait for the exit and all output; return the reason when a time limit passes first.

        A background child can hold the output open after the command itself has exited, so the
        limits apply until the output ends. An error in one of ``tasks`` is raised at once.
        """
        loop = asyncio.get_running_loop()
        deadline = math.inf if self._timeout is None else loop.time() + self._timeout
        pending = set(tasks)
        while pending:
            idle_deadline = (
                math.inf if self._idle_timeout is None else activity.last + self._idle_timeout
            )
            now = loop.time()
            if now >= deadline:
                return f"Process exceeded timeout of {self._timeout}s."
            if now >= idle_deadline:
                return f"Process exceeded idle timeout of {self._idle_timeout}s."
            limit = min(deadline, idle_deadline)
            done, pending = await asyncio.wait(
                pending,
                timeout=None if limit == math.inf else limit - now,
                return_when=asyncio.FIRST_EXCEPTION,
            )
            for task in done:
                task.result()
        return None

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
        proc = await self._spawn(args=args, cmd=cmd, capture=True)
        out_chunks: list[str] = []
        err_chunks: list[str] = []
        activity = _Activity()
        on_stdout = None if self._quietly else self._on_stdout
        on_stderr = None if self._quietly else self._on_stderr
        tasks = [
            asyncio.create_task(work)
            for work in (
                proc.wait(),
                _write_stdin(proc.stdin, self._input),
                _read_stream(proc.stdout, out_chunks, on_stdout, activity),
                _read_stream(proc.stderr, err_chunks, on_stderr, activity),
            )
        ]
        try:
            timeout_reason = await self._supervise(tasks, activity)
            if timeout_reason is not None:
                await _terminate_and_reap(proc)
                _, unread = await asyncio.wait(tasks, timeout=0.5)
                if unread:
                    _kill_process_group(proc)
        except BaseException:
            await _terminate_and_reap(proc)
            raise
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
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
