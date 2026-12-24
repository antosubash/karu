"""Names and keys under which a workflow's operations are saved and found again."""

from __future__ import annotations

import hashlib
from collections import Counter
from contextvars import ContextVar
from dataclasses import dataclass, field

from karu.workflow.types import MAX_KEY_LENGTH, WorkflowError

__all__ = ["FailureOrigin", "Scope", "active_scope", "stored_key"]

_SEPARATOR = " > "


def stored_key(key: str) -> str:
    """Shorten a key that is too long for its database column, keeping it unique."""
    if len(key) <= MAX_KEY_LENGTH:
        return key
    digest = hashlib.sha256(key.encode("utf-8", "surrogatepass")).hexdigest()
    return f"{key[: MAX_KEY_LENGTH - len(digest) - 1]}~{digest}"


@dataclass(slots=True, eq=False)
class Scope:
    """Where names must be unique: the workflow itself, or one attempt of a step or branch.

    A new attempt starts with a new scope but the same ``path``, so it finds what the attempt
    before it finished. Failures are kept under ``failure_path``, which names the attempt too, so
    that a new attempt runs again what failed in the last one.
    """

    ctx: object
    path: str = ""
    failure_path: str = ""
    outer: Scope | None = None
    in_branch: bool = False
    #: Whether an operation in this scope ended the turn.
    ended: bool = False
    used: set[tuple[str, str]] = field(default_factory=set)
    counts: Counter[str] = field(default_factory=Counter)
    #: How many attempts of each step this turn has gone through.
    attempts: Counter[str] = field(default_factory=Counter)

    def key(self, name: str) -> str:
        return self.path + _escape(name)

    def failure_key(self, name: str, attempt: int) -> str:
        return f"{self.failure_path}{_escape(name)} #{attempt}"

    def for_attempt(self, name: str, attempt: int, *, is_branch: bool) -> Scope:
        return Scope(
            self.ctx,
            path=self.key(name) + _SEPARATOR,
            failure_path=self.failure_key(name, attempt) + _SEPARATOR,
            outer=self,
            in_branch=self.in_branch or is_branch,
        )


def _escape(name: str) -> str:
    """Keep a name that contains the separator apart from a nested one."""
    return name.replace(">", ">>")


#: The innermost step attempt or branch that the current task runs in.
active_scope: ContextVar[Scope | None] = ContextVar("karu_workflow_scope", default=None)


@dataclass(frozen=True, slots=True)
class FailureOrigin:
    """The saved failures that an exception comes from, and the child runs behind them.

    ``retry()`` undoes these and no others: undoing a failure that the workflow handled would send
    the replay down another path than the rest of its history.
    """

    events: tuple[tuple[str, str], ...] = ()
    child_run_ids: tuple[str, ...] = ()

    @classmethod
    def of(cls, exc: BaseException | None) -> FailureOrigin:
        while exc is not None:
            if isinstance(exc, WorkflowError) and exc._saved_as is not None:
                return cls((exc._saved_as,), exc._child_run_ids)
            if isinstance(exc, BaseExceptionGroup):
                parts = [cls.of(inner) for inner in exc.exceptions]
                return cls(
                    tuple(event for part in parts for event in part.events),
                    tuple(run_id for part in parts for run_id in part.child_run_ids),
                )
            exc = exc.__cause__ or exc.__context__
        return cls()
