"""Instance-scoped QueueFake helper for asserting dispatched jobs, chains, and batches."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from functools import partial
from typing import Any

from karu._internal.callables import callable_name
from karu.event.queued import QueuedEventJob
from karu.queue.chains import Batch
from karu.queue.contracts import JobEnvelope
from karu.queue.job import job_name_of
from karu.queue.manager import QueueManager
from karu.testing._fakes import InstalledFake, swap_interceptor

__all__ = ["QueueFake"]


def _matches_job(job_obj: Any, job_cls: type[Any]) -> bool:
    if isinstance(job_obj, job_cls):
        return True
    return job_name_of(job_obj) == job_name_of(job_cls)


class QueueFake(InstalledFake):
    """Record jobs, chains, and batches dispatched on a QueueManager without executing them."""

    reads = ("pushed", "queued_listeners", "batched_jobs", "chained", "batches")

    def __init__(self, manager: QueueManager) -> None:
        super().__init__(partial(swap_interceptor, manager), self._intercept)
        self._pushed: list[tuple[Any, JobEnvelope, str]] = []
        self._chains: list[list[Any]] = []
        self._batches: list[tuple[Batch, list[Any]]] = []

    def _intercept(self, kind: str, data: dict[str, Any]) -> None:
        if kind == "push":
            self._pushed.append((data["job"], data["envelope"], str(data["connection"])))
        elif kind == "chain":
            self._chains.append(list(data["jobs"]))
        elif kind == "batch":
            self._batches.append((data["batch"], list(data["jobs"])))

    def pushed(self, job_cls: type[Any] | None = None) -> list[Any]:
        """Return pushed job instances, optionally filtered by class."""
        if job_cls is None:
            return [j for j, _, _ in self._pushed]
        return [j for j, _, _ in self._pushed if _matches_job(j, job_cls)]

    def queued_listeners(self, listener: Any = None) -> list[Any]:
        """Return pushed ``QueuedEventJob``s, optionally for one listener (callable or name)."""
        jobs = self.pushed(QueuedEventJob)
        if listener is None:
            return jobs
        if isinstance(listener, str):
            return [j for j in jobs if j.listener_name == listener]
        return [j for j in jobs if j.listener == listener]

    def assert_listener_queued(
        self, listener: Any, predicate: Callable[[Any], bool] | None = None
    ) -> None:
        """Assert a queued listener (handler or name) was pushed; ``predicate`` gets the event."""
        matches = self.queued_listeners(listener)
        if predicate is not None:
            matches = [j for j in matches if predicate(j.event)]
        if not matches:
            label = listener if isinstance(listener, str) else callable_name(listener)
            detail = " for an event matching predicate" if predicate is not None else ""
            raise AssertionError(f"Expected queued listener {label!r} to be pushed{detail}.")

    def assert_listener_not_queued(self, listener: Any) -> None:
        """Assert no queued-listener job was pushed for ``listener`` (handler or name)."""
        if self.queued_listeners(listener):
            label = listener if isinstance(listener, str) else callable_name(listener)
            raise AssertionError(f"Unexpected queued listener {label!r} was pushed.")

    def batched_jobs(self, job_cls: type[Any] | None = None) -> list[Any]:
        """Return all jobs dispatched inside batches, optionally filtered by class."""
        all_jobs = [j for _, jobs in self._batches for j in jobs]
        if job_cls is None:
            return all_jobs
        return [j for j in all_jobs if _matches_job(j, job_cls)]

    def chained(self) -> list[list[Any]]:
        """Return recorded job chains."""
        return [list(c) for c in self._chains]

    def batches(self) -> list[Batch]:
        """Return recorded Batch snapshots."""
        return [b for b, _ in self._batches]

    def assert_pushed(
        self,
        job_cls: type[Any],
        predicate: Callable[[Any], bool] | None = None,
    ) -> None:
        """Assert at least one matching job (and optional predicate) was pushed."""
        matches = self.pushed(job_cls)
        if predicate is not None:
            matches = [j for j in matches if predicate(j)]
        if not matches:
            detail = " matching predicate" if predicate is not None else ""
            raise AssertionError(f"Expected job {job_cls.__qualname__}{detail} to be pushed.")

    def assert_pushed_times(self, job_cls: type[Any], count: int) -> None:
        """Assert exactly ``count`` instances of ``job_cls`` were pushed."""
        actual = len(self.pushed(job_cls))
        if actual != count:
            raise AssertionError(
                f"Expected job {job_cls.__qualname__} to be pushed {count} time(s), got {actual}."
            )

    def assert_pushed_on(
        self,
        queue_name: str,
        job_cls: type[Any],
        predicate: Callable[[Any], bool] | None = None,
    ) -> None:
        """Assert ``job_cls`` (and optional predicate) was pushed onto ``queue_name``."""
        on_queue = [
            j for j, env, _ in self._pushed if _matches_job(j, job_cls) and env.queue == queue_name
        ]
        matches = [j for j in on_queue if predicate(j)] if predicate is not None else on_queue
        if not matches:
            if predicate is not None and on_queue:
                raise AssertionError(
                    f"Expected job {job_cls.__qualname__} matching predicate to be pushed on "
                    f"queue {queue_name!r} (saw {len(on_queue)} on that queue, none matched "
                    f"predicate)."
                )
            detail = " matching predicate" if predicate is not None else ""
            raise AssertionError(
                f"Expected job {job_cls.__qualname__}{detail} to be pushed on queue {queue_name!r}."
            )

    def assert_not_pushed(self, job_cls: type[Any]) -> None:
        """Assert no instance of ``job_cls`` was pushed."""
        matches = self.pushed(job_cls)
        if matches:
            raise AssertionError(
                f"Expected job {job_cls.__qualname__} not to be pushed, but saw {len(matches)}."
            )

    def assert_nothing_pushed(self) -> None:
        """Assert no jobs, chains, or batches were dispatched."""
        if self._pushed or self._chains or self._batches:
            raise AssertionError(
                f"Expected nothing to be pushed, but saw {len(self._pushed)} push(es), "
                f"{len(self._chains)} chain(s), and {len(self._batches)} batch(es)."
            )

    def assert_chained(self, job_classes: Sequence[type[Any]]) -> None:
        """Assert a chain matching ``job_classes`` in exact order was dispatched."""
        expected = [job_name_of(cls) for cls in job_classes]
        for chain_jobs in self._chains:
            actual = [job_name_of(j) for j in chain_jobs]
            if actual == expected:
                return
        raise AssertionError(f"Expected chain {expected!r} to be dispatched.")

    def assert_batched(self, predicate: Callable[[Batch], bool] | None = None) -> None:
        """Assert at least one batch (matching optional predicate) was dispatched."""
        matches = self.batches()
        if predicate is not None:
            matches = [b for b in matches if predicate(b)]
        if not matches:
            detail = " matching predicate" if predicate is not None else ""
            raise AssertionError(f"Expected a batch{detail} to be dispatched.")

    def assert_batched_job(
        self,
        job_cls: type[Any],
        predicate: Callable[[Any], bool] | None = None,
    ) -> None:
        """Assert at least one matching job (and optional predicate) was dispatched in a batch."""
        matches = self.batched_jobs(job_cls)
        if predicate is not None:
            matches = [j for j in matches if predicate(j)]
        if not matches:
            detail = " matching predicate" if predicate is not None else ""
            raise AssertionError(f"Expected batched job {job_cls.__qualname__}{detail}.")

    def assert_batched_job_times(self, job_cls: type[Any], count: int) -> None:
        """Assert exactly ``count`` instances of ``job_cls`` were dispatched in batches."""
        actual = len(self.batched_jobs(job_cls))
        if actual != count:
            raise AssertionError(
                f"Expected batched job {job_cls.__qualname__} {count} time(s), got {actual}."
            )
