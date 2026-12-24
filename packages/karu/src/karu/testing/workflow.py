"""Instance-scoped WorkflowFake for asserting workflow start, signal, and cancel calls."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, Self

from karu.workflow.manager import WorkflowManager
from karu.workflow.store import MemoryWorkflowStore
from karu.workflow.types import Workflow, WorkflowRun, clean_signal_name, workflow_name_of

__all__ = ["WorkflowFake", "fake_workflows"]


class _RecordingWorkflowManager(WorkflowManager):
    """WorkflowManager subclass recording start/signal/cancel without dispatching queue jobs."""

    def __init__(self, fake: WorkflowFake, *, workflows: tuple[type[Any], ...], clock: Any) -> None:
        super().__init__(
            store=MemoryWorkflowStore(clock=clock),
            workflows=workflows,
            queue_resolver=None,
            clock=clock,
            app=fake._app,
        )
        self._fake = fake

    def _resolve_workflow(self, workflow_cls_or_name: type[Any] | str) -> tuple[str, type[Any]]:
        """Accept a workflow that the app doesn't register: a fake start doesn't run it."""
        name = workflow_name_of(workflow_cls_or_name)
        if name not in self._registry and isinstance(workflow_cls_or_name, type):
            self.register(workflow_cls_or_name)
        return name, self._registry.get(name, Workflow)

    async def start(
        self,
        workflow_cls_or_name: type[Any] | str,
        payload: Mapping[str, Any] | None = None,
        *,
        run_id: str | None = None,
        queue: str | None = None,
        parent_run_id: str | None = None,
    ) -> str:
        rid = await super().start(
            workflow_cls_or_name,
            payload,
            run_id=run_id,
            queue=queue,
            parent_run_id=parent_run_id,
        )
        self._fake.started.append(
            (
                rid,
                workflow_name_of(workflow_cls_or_name),
                dict(payload) if payload is not None else {},
            )
        )
        return rid

    async def signal(self, run_id: str, name: str, payload: Any = None) -> None:
        self._fake.signaled.append((run_id, clean_signal_name(name), payload))
        if await self._store.get_run(run_id) is not None:
            await super().signal(run_id, name, payload)

    async def cancel(self, run_id: str) -> WorkflowRun:
        self._fake.cancelled.append(run_id)
        if await self._store.get_run(run_id) is not None:
            return await super().cancel(run_id)
        ts = self._now()
        return WorkflowRun(
            id=run_id,
            name="",
            status="cancelled",
            payload={},
            created_at=ts,
            updated_at=ts,
            completed_at=ts,
        )


class WorkflowFake:
    """Swap an App's WorkflowManager with a recording fake (sync or async context manager)."""

    def __init__(self, app_or_client: Any) -> None:
        self._app = getattr(app_or_client, "app", app_or_client)
        self.started: list[tuple[str, str, dict[str, Any]]] = []
        self.signaled: list[tuple[str, str, Any]] = []
        self.cancelled: list[str] = []
        self._manager = _RecordingWorkflowManager(
            self,
            workflows=self._app.workflows.registered_workflows(),
            clock=self._app.clock,
        )
        self._previous: WorkflowManager | None = None
        self._active = False

    @property
    def manager(self) -> WorkflowManager:
        return self._manager

    def __enter__(self) -> Self:
        self._previous = self._app.swap_workflows(self._manager)
        self._active = True
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._active:
            if self._previous is not None:
                self._app.swap_workflows(self._previous)
            self._previous = None
            self._active = False

    async def __aenter__(self) -> Self:
        return self.__enter__()

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.__exit__(exc_type, exc, tb)

    def assert_started(
        self,
        workflow_cls_or_name: type[Any] | str,
        *,
        predicate: Callable[[dict[str, Any]], bool] | None = None,
        times: int | None = None,
    ) -> list[tuple[str, str, dict[str, Any]]]:
        """Assert ``workflow_cls_or_name`` was started (optionally matching predicate/times)."""
        target = workflow_name_of(workflow_cls_or_name)
        matches = [
            entry
            for entry in self.started
            if entry[1] == target and (predicate is None or predicate(entry[2]))
        ]
        if times is None and not matches:
            raise AssertionError(
                f"Expected workflow {target!r} to be started; recorded: {self.started!r}"
            )
        if times is not None and len(matches) != times:
            raise AssertionError(
                f"Expected workflow {target!r} to be started {times} time(s), got {len(matches)}."
            )
        return matches

    def assert_not_started(self, workflow_cls_or_name: type[Any] | str) -> None:
        """Assert ``workflow_cls_or_name`` was never started."""
        target = workflow_name_of(workflow_cls_or_name)
        matches = [entry for entry in self.started if entry[1] == target]
        if matches:
            raise AssertionError(f"Unexpected start of workflow {target!r}: {matches!r}")

    def assert_signaled(
        self,
        run_id: str,
        name: str | None = None,
        *,
        predicate: Callable[[Any], bool] | None = None,
    ) -> list[tuple[str, str, Any]]:
        """Assert ``run_id`` received a matching signal."""
        matches = [
            entry
            for entry in self.signaled
            if entry[0] == run_id
            and (name is None or entry[1] == name)
            and (predicate is None or predicate(entry[2]))
        ]
        if not matches:
            raise AssertionError(
                f"Expected workflow {run_id!r} to be signaled (name={name!r}); "
                f"recorded: {self.signaled!r}"
            )
        return matches

    def assert_cancelled(self, run_id: str) -> None:
        """Assert ``run_id`` was cancelled."""
        if run_id not in self.cancelled:
            raise AssertionError(
                f"Expected workflow {run_id!r} to be cancelled; recorded: {self.cancelled!r}"
            )

    def assert_count(self, expected: int) -> None:
        """Assert exact total number of started workflows."""
        actual = len(self.started)
        if actual != expected:
            raise AssertionError(
                f"Expected {expected} started workflow(s), got {actual}: {self.started!r}"
            )


def fake_workflows(app_or_client: Any) -> WorkflowFake:
    """Return a ``WorkflowFake`` context manager bound to ``app_or_client``."""
    return WorkflowFake(app_or_client)
