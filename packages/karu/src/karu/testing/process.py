"""ContextVar-scoped ProcessFake helper for intercepting subprocess execution in tests."""

from __future__ import annotations

import fnmatch
from collections.abc import Callable, Sequence
from contextvars import ContextVar, Token
from typing import Any, Self

from karu.process.result import Result
from karu.testing._predicates import call_predicate

__all__ = ["ProcessFake", "current_process_fake"]

type ProcessPredicate = str | Callable[[str, Result], bool] | Callable[[str], bool]
type ProcessResponder = Result | Callable[[str], Result]

_active_process_fake: ContextVar[ProcessFake | None] = ContextVar(
    "karu_process_fake",
    default=None,
)


def current_process_fake() -> ProcessFake | None:
    """Return the active ``ProcessFake`` in the current context, if any."""
    return _active_process_fake.get()


class ProcessFake:
    """Intercept ``karu.process`` invocations via a ContextVar-scoped fake."""

    def __init__(self) -> None:
        self._rules: list[tuple[str, ProcessResponder]] = []
        self._prevent_stray = False
        self._recorded: list[tuple[str, Result]] = []
        self._tokens: list[Token[ProcessFake | None]] = []

    def __enter__(self) -> Self:
        self._tokens.append(_active_process_fake.set(self))
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._tokens:
            _active_process_fake.reset(self._tokens.pop())

    def fake(self, pattern: str, result_or_fn: ProcessResponder) -> Self:
        """Register a wildcard command pattern mapped to a ``Result`` or callable."""
        self._rules.append((pattern, result_or_fn))
        return self

    @staticmethod
    def result(
        stdout: str = "",
        stderr: str = "",
        exit_code: int = 0,
        *,
        command: str = "",
        duration_ms: float = 0.0,
    ) -> Result:
        """Build a ``Result`` convenience object."""
        return Result(
            command=command,
            returncode=exit_code,
            stdout=stdout,
            stderr=stderr,
            duration_ms=duration_ms,
        )

    def sequence(
        self,
        results: Sequence[Result],
        *,
        pattern: str = "*",
        repeat_last: bool = False,
    ) -> Self:
        """Register an ordered sequence of ``Result`` values for ``pattern``."""
        items = list(results)
        if not items:
            raise ValueError("ProcessFake.sequence() requires at least one result.")
        index = 0

        def _next(_cmd: str) -> Result:
            nonlocal index
            if index < len(items):
                chosen = items[index]
                index += 1
                return chosen
            if repeat_last:
                return items[-1]
            raise AssertionError(f"Process fake sequence exhausted for pattern {pattern!r}.")

        return self.fake(pattern, _next)

    def prevent_stray_processes(self, flag: bool = True) -> Self:
        """Fail when a command does not match any registered rule."""
        self._prevent_stray = flag
        return self

    def handle(self, command: str, *, cmd_repr: str | tuple[str, ...] | None = None) -> Result:
        """Resolve a fake result for ``command`` and record the invocation."""
        matched: ProcessResponder | None = None
        for pattern, responder in self._rules:
            if fnmatch.fnmatchcase(command, pattern):
                matched = responder
                break

        if matched is None:
            if self._prevent_stray:
                raise AssertionError(f"Stray process execution prevented: {command}")
            res = Result(
                command=command if cmd_repr is None else cmd_repr,
                returncode=0,
                stdout="",
                stderr="",
                duration_ms=0.0,
            )
        elif isinstance(matched, Result):
            res = matched
        else:
            res = matched(command)

        if cmd_repr is not None and res.command == "":
            res = Result(
                command=cmd_repr,
                returncode=res.returncode,
                stdout=res.stdout,
                stderr=res.stderr,
                duration_ms=res.duration_ms,
            )
        self._recorded.append((command, res))
        return res

    def recorded(self) -> list[tuple[str, Result]]:
        """Return a snapshot list of ``(command, result)`` pairs."""
        return list(self._recorded)

    @staticmethod
    def _matches(predicate: ProcessPredicate, command: str, result: Result) -> bool:
        if isinstance(predicate, str):
            return fnmatch.fnmatchcase(command, predicate)
        return call_predicate(predicate, command, result)

    def assert_ran(self, predicate: ProcessPredicate) -> None:
        """Assert at least one recorded command matched ``predicate``."""
        if not any(self._matches(predicate, cmd, res) for cmd, res in self._recorded):
            raise AssertionError(f"Expected process matching {predicate!r} to have run.")

    def assert_ran_times(self, predicate: ProcessPredicate, count: int) -> None:
        """Assert exactly ``count`` recorded commands matched ``predicate``."""
        actual = sum(1 for cmd, res in self._recorded if self._matches(predicate, cmd, res))
        if actual != count:
            raise AssertionError(
                f"Expected process matching {predicate!r} to run {count} time(s), got {actual}."
            )

    def assert_not_ran(self, predicate: ProcessPredicate) -> None:
        """Assert no recorded command matched ``predicate``."""
        if any(self._matches(predicate, cmd, res) for cmd, res in self._recorded):
            raise AssertionError(f"Expected no process matching {predicate!r} to have run.")

    def assert_nothing_ran(self) -> None:
        """Assert no processes were recorded."""
        if self._recorded:
            cmds = ", ".join(cmd for cmd, _ in self._recorded)
            raise AssertionError(f"Expected no processes to have run, but saw: {cmds}.")
