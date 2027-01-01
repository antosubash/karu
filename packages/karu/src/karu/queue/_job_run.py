"""One attempt at a job: run its body, then settle it with the driver, its chain and its batch."""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from functools import partial
from typing import Any, Literal

from karu._internal.callables import await_if_needed
from karu._internal.outage import is_unreachable
from karu._internal.scope import (
    _find_reporter,
    after_commit_callbacks,
    enter_unit,
    get_log_attrs,
    merge_cow_attrs,
    set_hidden_log_attrs,
    set_log_attrs,
)
from karu._internal.signals import being_cancelled
from karu.metrics.collectors import record_queue_job
from karu.queue._debounce import claim_debounced
from karu.queue._job_options import is_permanent
from karu.queue._manager_helpers import push_unique, queue_span_attrs, queue_tracer
from karu.queue._report import contained, log_job_event, report_end, report_queue_error
from karu.queue.contracts import (
    UNREADABLE_JOB,
    Failer,
    JobEnvelope,
    JobFailed,
    JobProcessed,
    JobProcessing,
    JobReleasedError,
    JobTimeoutError,
    QueueError,
    Renewer,
    UnknownJobError,
    UnknownListenerError,
    now_ts,
    runs_inline,
)
from karu.queue.job import FunctionJob, job_middleware_of
from karu.tracing.context import active_traceparent, continue_trace

__all__ = ["JobRun"]

type Outcome = Literal["succeeded", "failed", "released"]

# While an app is deployed, workers with the old code can take jobs that only the new code knows.
_UNKNOWN_JOB_DELAY = 30.0
_UNKNOWN_JOB_LIMIT = 600.0


@dataclass(slots=True)
class JobRun:
    """One attempt at ``envelope``. ``outcome`` is final once ``execute`` returns or raises."""

    manager: Any
    envelope: JobEnvelope
    driver: Any = None
    receipt_id: str | None = None
    connection: str = "default"
    log_lifecycle: bool = False
    popped_at: float = field(default_factory=time.monotonic)
    outcome: Outcome = "succeeded"
    settled: bool = False
    result: Any = None
    _thread_left_running: bool = False
    _started: float = field(default_factory=time.perf_counter)
    _duration_ms: float | None = None
    _held_until: float = 0.0  # in time.monotonic()
    _stopping: bool = False
    _unanswered: list[BaseException] = field(default_factory=list)  # see report_end
    _ending: Callable[[], Awaitable[None]] | None = None

    def __post_init__(self) -> None:
        self._note_renewed(self.popped_at)

    def _note_renewed(self, at: float) -> None:
        if self._renews:
            self._held_until = at + self.driver.retry_after

    @property
    def _reserved(self) -> bool:
        return self.driver is not None and self.receipt_id is not None

    @property
    def _renews(self) -> bool:
        return self._reserved and isinstance(self.driver, Renewer)

    @property
    def _can_retry(self) -> bool:
        return self._reserved and not runs_inline(self.driver)

    async def execute(self, *, rethrow: bool = False) -> Any:
        """Run the job in its own unit and tracing span, and return the job's result."""
        attrs = queue_span_attrs(self.envelope)
        async with enter_unit(self.manager.app, clock=self.manager.clock) as unit:
            self._name_job_in_logs()
            tracer = queue_tracer(self.manager)
            # A job that runs at once is inside the span of its dispatch, and stays there.
            with continue_trace(self.envelope.traceparent, leave_span=self._can_retry):
                async with tracer.start_span("queue.process", attrs) as span:
                    # What the job dispatches is its own to handle, even if it runs after a commit.
                    with after_commit_callbacks(False):
                        error = await self._process(unit)
                    if error is not None:
                        span.record_exception(error)
                        if rethrow:
                            raise error
        return self.result

    def _name_job_in_logs(self) -> None:
        """Let every line that is logged during the job say which job it is, and for whom."""
        attrs = {"job": self.envelope.job_name, "job_id": self.envelope.id}
        if self.envelope.request_id is not None:
            attrs["request_id"] = self.envelope.request_id
        set_log_attrs(merge_cow_attrs(get_log_attrs(), attrs))

    async def _process(self, unit: Any) -> BaseException | None:
        if self.envelope.locale is not None:
            unit.locale = self.manager.app.translations.match(self.envelope.locale)
        error = await self._attempt(unit)
        self._record_outcome()
        return error

    def _record_outcome(self) -> None:
        if self.outcome != "released":
            label = "processed" if self.outcome == "succeeded" else "failed"
            record_queue_job(self.manager.app, self.envelope.queue, label)

    async def _attempt(self, unit: Any) -> BaseException | None:
        envelope = self.envelope
        try:
            job_obj = self.manager.registry.deserialize(envelope.job_name, envelope.payload)
        except (UnknownJobError, TypeError, ValueError, KeyError) as exc:
            if isinstance(exc, UnknownJobError) and self._may_be_deployed_soon():
                await self._end(self._leave_to_newer_worker, exc)
                return exc
            self._freeze_duration()
            await self._end(self._fail, exc)
            await self._emit_processed(None, exc)
            return exc
        if await self._was_cancelled() or await self._was_replaced():
            return None
        if envelope.attempts > envelope.max_tries and self._renews:
            # Its last tries never reported back, so it may be what stops the workers. Without
            # renewal it may just be a long job that is still running.
            exhausted = QueueError(
                f"Job {envelope.job_name!r} was started {envelope.max_tries} time(s) without "
                "finishing; its worker may have been killed."
            )
            self._freeze_duration()
            await self._end(self._fail, exhausted)
            await self._emit_processed(job_obj, exhausted)
            return exhausted
        await self.manager.emit_event(JobProcessing(envelope=envelope, job=job_obj))
        if self.log_lifecycle:
            log_job_event(self.manager, "info", "queue.job.processing", envelope)
        self._started = time.perf_counter()
        error = await self._run_body(job_obj, unit)
        self._freeze_duration()
        if error is None:
            await self._end(self._succeed)
        elif isinstance(error, JobReleasedError):
            await self._end(self._release, error)
        elif isinstance(error, UnknownListenerError) and self._may_be_deployed_soon():
            await self._end(self._leave_to_newer_worker, error)
        else:
            unknown = isinstance(error, UnknownListenerError)
            permanent = unknown or is_permanent(job_obj, error)
            await self._end(self._retry_or_fail, error, permanent=permanent)
        await self._emit_processed(job_obj, error)
        return None if isinstance(error, JobReleasedError) else error

    async def _run_body(self, job_obj: Any, unit: Any) -> BaseException | None:
        """Run the body and its finish callbacks; return its error instead of raising it."""
        error: BaseException | None = None
        async with self._renewing():
            set_hidden_log_attrs(self.envelope.hidden_log_attrs)
            try:
                self.result = await self._call(job_obj)
            except (KeyboardInterrupt, SystemExit):
                raise
            except asyncio.CancelledError as exc:
                if being_cancelled():
                    raise
                error = QueueError(f"Job {self.envelope.job_name!r} was cancelled by its own code.")
                error.__cause__ = exc
            except BaseException as exc:
                error = exc
            finally:
                set_hidden_log_attrs(())
            if unit.finisher is not None:
                await unit.finisher.drain(_find_reporter(self.manager.app))
        return error

    async def _call(self, job_obj: Any) -> Any:
        """Run the job's middleware and body within the job's timeout."""

        async def _invoke() -> Any:
            # The worker runs a sync function in a thread; its ``handle`` would block the loop.
            body = job_obj.body if isinstance(job_obj, FunctionJob) else job_obj.handle
            if inspect.iscoroutinefunction(body):
                return await body()
            try:
                result = await _run_in_thread(body)
            except asyncio.CancelledError:
                self._thread_left_running = True
                raise
            return await await_if_needed(result)

        envelope = self.envelope
        try:
            async with asyncio.timeout(envelope.timeout) as limit:
                return await _run_middleware(job_middleware_of(job_obj), job_obj, envelope, _invoke)
        except TimeoutError as exc:
            if not limit.expired():
                raise  # the job's own, for example from a socket
            raise JobTimeoutError(
                f"Job {envelope.job_name!r} timed out after {envelope.timeout}s."
            ) from exc

    @asynccontextmanager
    async def _renewing(self) -> AsyncGenerator[None]:
        """Keep the reservation alive, so that a long job is not given to a second worker."""
        if not self._renews:
            yield
            return
        interval = max(0.01, self.driver.retry_after / 3)
        renewal = asyncio.create_task(self._renew_until_cancelled(interval))
        try:
            yield
        finally:
            renewal.cancel()
            await asyncio.gather(renewal, return_exceptions=True)

    async def _renew_until_cancelled(self, interval: float) -> None:
        while True:
            await asyncio.sleep(interval)
            asked_at = time.monotonic()
            try:
                held = await self.driver.renew(self.receipt_id)
            except Exception as exc:
                self._log("warning", "queue.job.renew_failed", error=str(exc))
                continue
            if not held:
                self._held_until = 0.0
                return  # settling the job finds this out too, and logs it
            self._note_renewed(asked_at)

    # --- settling ---------------------------------------------------------------------------

    async def _succeed(self) -> None:
        duration_ms = self._elapsed_ms()
        held = await self._ack()
        self.outcome = "succeeded"  # also after a crash, which counted it as failed
        if not held:
            return
        if self.log_lifecycle:
            self._log("info", "queue.job.processed", duration_ms=duration_ms)
        await self._after_success(advance=True)

    async def _release(self, released: JobReleasedError) -> None:
        self.outcome = "released"
        duration_ms = self._elapsed_ms()
        if self._can_retry:
            if not await self._give_back(released.delay):
                return
            self._log("debug", "queue.job.released", delay=released.delay, duration_ms=duration_ms)
            return
        self.settled = True
        self._log("warning", "queue.job.release_dropped", reason=str(released))
        await self._after_failure(released)

    async def _give_back(self, delay: float) -> bool:
        """Queue the job again without using up a try, because this one didn't fail."""
        undo = replace(self.envelope, attempts=max(0, self.envelope.attempts - 1))
        return self._note_settled(
            await self._report_end(self.driver.release, self.receipt_id, undo, delay=delay)
        )

    def _may_be_deployed_soon(self) -> bool:
        """Whether to keep a job that this worker's code doesn't know for a newer worker."""
        if not self._can_retry or self.envelope.job_name == UNREADABLE_JOB:
            return False
        since = self.envelope.unknown_since
        return since is None or now_ts(self.manager.clock) - since < _UNKNOWN_JOB_LIMIT

    async def _leave_to_newer_worker(self, error: BaseException) -> None:
        """Queue the job again without using up a try, and say so once."""
        self.outcome = "released"
        first_time = self.envelope.unknown_since is None
        if first_time:
            self.envelope = replace(self.envelope, unknown_since=now_ts(self.manager.clock))
        if await self._give_back(_UNKNOWN_JOB_DELAY) and first_time:
            self._log(
                "warning", "queue.job.unknown",
                error=str(error), delay=_UNKNOWN_JOB_DELAY, fails_after=_UNKNOWN_JOB_LIMIT,
            )  # fmt: skip

    async def give_back_interrupted(self) -> None:
        """Queue a job again that a stopping worker cancelled, unless it was settled already.

        A job that had ended is settled as it ended, with one last call.
        """
        if self.settled:
            return
        self._stopping = True  # the worker doesn't wait for the queue
        if self._ending is not None:
            await self._contained("settle_interrupted", self._ending)
        elif self._can_retry:
            self._log("warning", "queue.job.interrupted", duration_ms=self._elapsed_ms())
            await self._contained("release_interrupted", self._give_back, self._thread_grace())

    def _thread_grace(self) -> float:
        """How long to wait for a thread that can't be stopped, as for a worker that died."""
        if self._thread_left_running and isinstance(self.driver, Renewer):
            return self.driver.retry_after
        return 0.0

    async def _retry_or_fail(self, error: BaseException, *, permanent: bool = False) -> None:
        tries_left = self.envelope.attempts < self.envelope.max_tries
        if self._can_retry and tries_left and not permanent:
            delay = max(_backoff_delay(self.envelope), self._thread_grace())
            failure = self._failure(error)
            held = await self._report_end(
                self.driver.release, self.receipt_id, self.envelope, delay=delay
            )
            self.outcome = "released"
            if not self._note_settled(held):
                return
            self._log("warning", "queue.job.retrying", delay=delay, **failure)
            return
        await self._fail(error)

    def _failure(self, error: BaseException) -> dict[str, Any]:
        return {"error": f"{type(error).__name__}: {error}", "duration_ms": self._elapsed_ms()}

    async def _ack(self) -> bool:
        """Remove the job from its queue; False when the reservation has lapsed."""
        held = not self._reserved or await self._report_end(self.driver.ack, self.receipt_id)
        return self._note_settled(held)

    async def _report_end(self, call: Callable[..., Awaitable[Any]], *a: Any, **k: Any) -> bool:
        return await report_end(
            self.manager, self.envelope, call, *a,
            held_until=self._held_until,
            wait_until=0.0 if self._stopping else self._held_until,
            unanswered=self._unanswered,
            **k,
        )  # fmt: skip

    async def _end(self, step: Callable[..., Awaitable[None]], *args: Any, **kwargs: Any) -> None:
        """Settle the job with ``step``, and remember it for when this is interrupted."""
        self._ending = partial(step, *args, **kwargs)
        await self._ending()

    async def _fail(self, error: BaseException) -> None:
        """Move the job to the failed jobs, then run contained (never fatal) bookkeeping."""
        self.outcome = "failed"
        failure = self._failure(error)
        if self._reserved and isinstance(self.driver, Failer):
            held = await self._report_end(
                self.driver.fail,
                self.receipt_id,
                self.envelope,
                error,
                connection=self.connection,
            )
            held = self._note_settled(held)
        else:
            held = await self._ack()
        if not held:
            self.outcome = "released"
            return
        self._log("warning", "queue.job.failed", **failure)
        await self._after_failure(error)
        await self._contained(
            "event.job_failed", self.manager.emit_event,
            JobFailed(envelope=self.envelope, err=error, duration_ms=failure["duration_ms"]),
        )  # fmt: skip

    def _note_settled(self, held: bool) -> bool:
        self.settled = True
        if not held:
            # Another worker has the job now, and with it the job's chain, batch and unique lock.
            self._log("warning", "queue.job.reservation_lapsed")
        return held

    async def recover_from_crash(self, error: BaseException) -> None:
        """Hand the job back after an error outside its body, so that the worker can go on."""
        await report_queue_error(
            self.manager, "queue.worker.job_crashed", error,
            job=self.envelope.job_name, job_id=self.envelope.id, connection=self.connection,
        )  # fmt: skip
        self.outcome = "failed"
        if not self.settled:
            if self._ending is not None and isinstance(error, Exception) and is_unreachable(error):
                await self._contained("settle_after_crash", self._ending)
            else:
                step = "release_after_crash"
                if self.envelope.attempts >= self.envelope.max_tries:
                    step = "fail_after_crash"
                self._unanswered.clear()  # this is another report than the unanswered one
                await self._contained(step, self._retry_or_fail, error)
            if not self.settled and self._renews:
                self.outcome = "released"  # a worker takes it again once its reservation lapses
        self._record_outcome()

    async def _was_cancelled(self) -> bool:
        """Ack (without running) a job whose batch was cancelled; True when it was settled."""
        if self.envelope.batch_id is None:
            return False
        batch = await self.manager.batches.find(self.envelope.batch_id)
        if batch is None or not batch.cancelled():
            return False
        if await self._ack():
            await self._after_success(advance=False)
        return True

    async def _was_replaced(self) -> bool:
        """Ack (without running) a debounced job that a newer dispatch replaced."""
        if self.envelope.debounce_key is None:
            return False
        try:
            if await claim_debounced(self.manager, self.envelope):
                return False
        except Exception as exc:
            # An unreachable cache must not use up the job's tries: better one extra run.
            self._log("warning", "queue.job.debounce_failed", error=str(exc))
            return False
        await self._ack()
        self._log("debug", "queue.job.debounced")
        return True

    # --- bookkeeping after the job is settled -----------------------------------------------

    async def _after_success(self, *, advance: bool) -> None:
        await self._release_unique()
        if advance and self.envelope.chain:
            # On the sync queue the push runs the job, which must not run again when it fails.
            retries = 1 if self.manager.runs_inline(self.connection) else 3
            await self._contained("chain.advance", self._advance_chain, _retries=retries)
        if self.envelope.batch_id is not None:
            batches = self.manager.batches
            outcome = await self._contained(
                "batch.record_success", batches.record_success, self.envelope.batch_id, _retries=3
            )
            await self._contained("batch.callbacks", self.manager.settle_batch, outcome)

    async def _after_failure(self, error: BaseException) -> None:
        envelope = self.envelope
        await self._release_unique()
        if envelope.batch_id is not None:
            outcome = await self._contained(
                "batch.record_failure", self.manager.batches.record_failure,
                envelope.batch_id, envelope.id, _retries=3,
            )  # fmt: skip
            await self._contained(
                "batch.callbacks", self.manager.settle_batch, outcome, error=error
            )
        if envelope.chain_catch:
            await self._contained(
                "chain.catch", self.manager.handle_chain_failure, envelope, error,
                connection=self.connection,
            )  # fmt: skip

    async def _release_unique(self) -> None:
        await self._contained("release_unique", self.manager.release_unique_lock, self.envelope)

    async def _advance_chain(self) -> None:
        envelope = self.envelope
        next_env = replace(
            JobEnvelope.from_dict(envelope.chain[0]),
            chain=envelope.chain[1:],
            chain_id=envelope.chain_id,
            chain_catch=envelope.chain_catch,
            available_at=now_ts(self.manager.clock),
        )
        if next_env.traceparent is None:
            next_env = replace(next_env, traceparent=active_traceparent())
        driver = self.manager.use(self.connection)
        if await push_unique(self.manager, next_env, driver.push, driver=driver) is not None:
            return
        refused = QueueError(
            f"The chain stopped before {next_env.job_name!r}: that unique job is already queued."
        )
        log_job_event(self.manager, "warning", "queue.chain.stopped", next_env, error=str(refused))
        await self.manager.handle_chain_failure(next_env, refused, connection=self.connection)

    async def _emit_processed(self, job_obj: Any, error: BaseException | None) -> None:
        event = JobProcessed(
            envelope=self.envelope,
            job=job_obj,
            err=error,
            duration_ms=self._elapsed_ms(),
        )
        await self._contained("event.job_processed", self.manager.emit_event, event)

    async def _contained(
        self, step: str, fn: Callable[..., Awaitable[Any]], *a: Any, **k: Any
    ) -> Any:
        return await contained(self.manager, step, self.envelope, fn, *a, **k)

    def _log(self, level: str, event: str, **fields: Any) -> None:
        log_job_event(self.manager, level, event, self.envelope, **fields)

    def _freeze_duration(self) -> float:
        if self._duration_ms is None:
            self._duration_ms = round((time.perf_counter() - self._started) * 1000.0, 2)
        return self._duration_ms

    def _elapsed_ms(self) -> float:
        if self._duration_ms is not None:
            return self._duration_ms
        return round((time.perf_counter() - self._started) * 1000.0, 2)


def _backoff_delay(envelope: JobEnvelope) -> float:
    if not envelope.backoff:
        return 0.0
    idx = min(max(0, envelope.attempts - 1), len(envelope.backoff) - 1)
    return max(0.0, float(envelope.backoff[idx]))


async def _run_in_thread(fn: Callable[[], Any]) -> Any:
    """Run ``fn`` in a thread of its own.

    A timed-out thread can't be stopped, so in a shared pool it would keep later jobs waiting.
    """
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="karu-q")
    try:
        context = contextvars.copy_context()
        return await asyncio.get_running_loop().run_in_executor(executor, context.run, fn)
    finally:
        executor.shutdown(wait=False)


async def _run_middleware(
    middleware: Sequence[Any],
    job_obj: Any,
    envelope: JobEnvelope,
    handler: Callable[[], Awaitable[Any]],
) -> Any:
    async def _call_at(index: int) -> Any:
        if index >= len(middleware):
            return await handler()
        mw = middleware[index]
        return await mw.handle(job_obj, envelope, lambda: _call_at(index + 1))

    return await _call_at(0)
