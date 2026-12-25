"""Names and keys under which a workflow's operations are saved and found again."""

from __future__ import annotations

import asyncio
import hashlib
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from karu.workflow.types import (
    MAX_KEY_LENGTH,
    FatalStepError,
    StepFailedError,
    WorkflowCancelledError,
    WorkflowError,
    _ScopeClosedError,
    _TurnEndedError,
    clean_name,
)

__all__ = [
    "Scope",
    "active_scope",
    "failures_behind",
    "is_failure",
    "is_final_failure",
    "is_turn_end",
    "keyed_group",
    "named_branches",
    "stored_key",
    "without_turn_end",
]

_SEPARATOR = " > "


#: Of a step's name in the path of what runs inside it.
_MAX_STEP_LENGTH = 48
#: A stored key keeps its first 190 characters, so it starts with the whole path of its scope.
_MAX_PATH_LENGTH = MAX_KEY_LENGTH - 65


def stored_key(key: str, limit: int = MAX_KEY_LENGTH) -> str:
    """Shorten a key that is too long for its database column, keeping it unique."""
    if len(key) <= limit:
        return key
    digest = hashlib.sha256(key.encode("utf-8", "surrogatepass")).hexdigest()
    if limit < MAX_KEY_LENGTH:
        digest = digest[:16]
    return f"{key[: limit - len(digest) - 1]}~{digest}"


@dataclass(slots=True, eq=False)
class Scope:
    """Where names must be unique: the workflow itself, or one attempt of a step or branch.

    A new attempt starts with a new scope but the same ``path``, so it finds what the attempt
    before it finished, and the failures it handled.
    """

    ctx: object
    path: str = ""
    outer: Scope | None = None
    in_branch: bool = False
    #: Whether an operation in this scope ended the turn.
    ended: bool = False
    #: Whether the workflow or attempt is over, so that nothing may start in this scope any more.
    closed: bool = False
    #: The last event that this turn had reached when an operation was last started here.
    last_used: int = 0
    #: Where the attempt runs, while it does.
    task: asyncio.Task[Any] | None = None
    used: set[tuple[str, str]] = field(default_factory=set)
    counts: Counter[str] = field(default_factory=Counter)
    #: The tasks that called ``ctx.parallel()`` without a key here.
    groupers: set[asyncio.Task[Any] | None] = field(default_factory=set)
    #: How many attempts of each step this turn has gone through.
    attempts: Counter[str] = field(default_factory=Counter)

    def key(self, name: str) -> str:
        return self.path + _escape(name)

    def failure_key(self, name: str, attempt: int) -> str:
        return f"{self.key(name)} #{attempt}"

    def for_attempt(self, name: str, *, is_branch: bool) -> Scope:
        path = self.path + stored_key(_escape(name), _MAX_STEP_LENGTH) + _SEPARATOR
        if len(path) > _MAX_PATH_LENGTH:
            raise WorkflowError(
                f"Workflow step {name!r} is nested too deep. Use fewer levels or shorter names."
            )
        return Scope(
            self.ctx,
            path=path,
            outer=self,
            in_branch=self.in_branch or is_branch,
        )

    def operation(self) -> Scope:
        """A scope for one operation other than a step, to wait for it as for a step at work."""
        return Scope(self.ctx, path=self.path, outer=self, in_branch=self.in_branch)

    def next_group(self) -> tuple[str, bool]:
        """Number a ``ctx.parallel()`` without a key, and say if it gets the same one every turn.

        It does if all such calls before it had to come first: this task made them, or got to know
        of them when it was created, or it runs the workflow or attempt itself and their tasks are
        done. Whether the calls overlap says nothing, because a replayed one takes no time.
        """
        task = asyncio.current_task()
        known = _known_groups.get()
        is_ordered = known.get(self, 0) == self.counts["parallel"] or (
            task is self.task
            and all(each is None or each.done() for each in self.groupers - {task})
        )
        self.counts["parallel"] += 1
        self.groupers.add(task)
        number = self.counts["parallel"]
        _known_groups.set(
            {scope: count for scope, count in known.items() if not scope.closed} | {self: number}
        )
        return f"parallel:{number}", is_ordered

    def chain(self) -> Iterator[Scope]:
        """This scope and those around it, innermost first."""
        scope: Scope | None = self
        while scope is not None:
            yield scope
            scope = scope.outer


def keyed_group(key: str) -> str:
    """The name of a ``ctx.parallel()`` with a key. A colon in it can't end the key early."""
    return "parallel:" + clean_name(key, label="parallel key").replace(":", "::")


def named_branches(
    group: str, branches: Sequence[Callable[[], Any] | tuple[str, Callable[[], Any]]]
) -> dict[str, Callable[[], Any]]:
    """The branches of a ``ctx.parallel()`` by the step name that each is saved under."""
    resolved: dict[str, Callable[[], Any]] = {}
    for idx, branch in enumerate(branches):
        if (
            isinstance(branch, tuple)
            and len(branch) == 2
            and isinstance(branch[0], str)
            and callable(branch[1])
        ):
            name = f"{group}:name:{clean_name(branch[0], label='parallel branch name')}"
            branch_fn = branch[1]
        elif callable(branch):
            name, branch_fn = f"{group}:branch_{idx}", branch
        else:
            raise TypeError("ctx.parallel() expects zero-arg callables or (name, callable) tuples.")
        if name in resolved:
            raise ValueError(f"Duplicate parallel branch name {name!r}.")
        resolved[name] = branch_fn
    return resolved


def _escape(name: str) -> str:
    """Keep a name that contains the separator apart from a nested one."""
    return name.replace(">", ">>")


#: The innermost step attempt or branch that the current task runs in.
active_scope: ContextVar[Scope | None] = ContextVar("karu_workflow_scope", default=None)

#: How many calls of ``ctx.parallel()`` without a key came before the current task's next one, by
#: scope. A new task starts with a copy of what the task that created it knew.
_known_groups: ContextVar[Mapping[Scope, int]] = ContextVar(
    "karu_workflow_groups", default=MappingProxyType({})
)


def failures_behind(exc: BaseException | None) -> tuple[tuple[str, str], ...]:
    """The saved events that ``exc`` comes from, which ``retry()`` undoes.

    Only ``exc`` itself and what it was explicitly raised ``from`` count. A failure that the
    workflow handled before it ran into another error stays: undoing it would send the replay down
    another path than the rest of its history.
    """
    seen: set[int] = set()  # an exception can be its own cause
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, WorkflowError) and exc._undoes:
            return exc._undoes
        if isinstance(exc, BaseExceptionGroup):
            events = tuple(event for inner in exc.exceptions for event in failures_behind(inner))
            if events:
                return events
        exc = exc.__cause__
    return ()


def is_turn_end(exc: BaseException | None) -> bool:
    """Whether ``exc`` only passes on that the turn ends, and is no failure of its own.

    An error raised while handling the end of the turn counts as well.
    """
    seen: set[int] = set()
    links = [exc]
    while links:
        link = links.pop()
        if link is None or id(link) in seen:
            continue
        seen.add(id(link))
        if isinstance(link, _TurnEndedError):
            return True
        if isinstance(link, BaseExceptionGroup):
            return all(is_turn_end(inner) for inner in link.exceptions)
        links += (link.__cause__, link.__context__)
    return False


def without_turn_end(group: BaseExceptionGroup[Any]) -> BaseExceptionGroup[Any]:
    """``group`` without the end of the turn, which a wait in another task of it may have added."""
    return group.split(_TurnEndedError)[1] or group


def is_failure(exc: BaseException) -> bool:
    """Whether ``exc`` is a failure of the code that raised it, and no reason to stop the worker.

    That includes the cancellation of something it awaited, but not its own, and the result of a
    task that went on after the step that started it.
    """
    if isinstance(exc, BaseExceptionGroup):
        return all(is_failure(inner) for inner in exc.exceptions)
    return isinstance(exc, (Exception, asyncio.CancelledError, _ScopeClosedError))


def is_final_failure(exc: BaseException) -> bool:
    """Whether trying again is pointless: ``fatal()``, here or in an inner step, or a cancel."""
    if isinstance(exc, BaseExceptionGroup):
        return any(is_final_failure(inner) for inner in exc.exceptions)
    return isinstance(exc, (FatalStepError, WorkflowCancelledError)) or (
        isinstance(exc, StepFailedError) and exc.fatal
    )
