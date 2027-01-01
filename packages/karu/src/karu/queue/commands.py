"""Console commands for queue workers, failed jobs and clearing."""

from __future__ import annotations

import contextlib
from dataclasses import asdict, replace
from datetime import timedelta
from typing import Any

import click

from karu._boot_state_checks import warn_about_state
from karu._internal.json import encode_json_str
from karu._internal.outage import service_errors
from karu._internal.signals import stop_on_signals
from karu.config.env import parse_duration
from karu.console._click import ValueOption
from karu.console._reload import RELOAD_OPTION
from karu.console._serve import url_host
from karu.console.command import ConsoleContext
from karu.dates import now
from karu.queue._failed_fmt import (
    format_failed_at,
    format_failed_records,
    format_failed_table_rows,
    printable,
)
from karu.queue.contracts import Failer, QueueCounts, QueueError, Sizer
from karu.queue.failed import FailedJob
from karu.queue.worker import Worker

__all__ = [
    "QueueClearCommand",
    "QueueFailedCommand",
    "QueueFlushCommand",
    "QueueForgetCommand",
    "QueueRetryCommand",
    "QueueShowCommand",
    "QueueStatusCommand",
    "QueueWorkCommand",
]


_FAILED_LIMIT = 50
_CONNECTION = ValueOption(["--connection"], help="Queue connection, if not the default.")


def _shown(c: ConsoleContext, stored: FailedJob) -> FailedJob:
    """Prepare a job for the terminal, without the secrets that the app's log leaves out."""
    job = stored.without_secrets(c.app.options.log_secret_keys)
    return replace(
        job,
        uuid=printable(job.uuid),
        connection=printable(job.connection),
        queue=printable(job.queue),
        exception=printable(job.exception),
        job_name=printable(job.job_name),
        job_id=printable(job.job_id),
        request_id=None if job.request_id is None else printable(job.request_id),
    )


class QueueWorkCommand:
    """Run the async queue worker loop."""

    name = "queue:work"
    production_worker = True  # see Console.execute
    description = "Process jobs from the queue."
    params = (
        ValueOption(
            ["--queue"],
            help="Queue names, separated by commas, most important first (QUEUE_DEFAULT).",
        ),
        _CONNECTION,
        ValueOption(["--max-jobs"], type=int, help="Stop after this many jobs."),
        ValueOption(
            ["--concurrency"], type=int, default=1, show_default=True, help="Jobs run at once."
        ),
        ValueOption(
            ["--shutdown-timeout"],
            type=parse_duration,
            metavar="DURATION",
            help=(
                "How long to wait for running jobs, such as 30 or 1m "
                "(ServerConfig.shutdown_timeout)."
            ),
        ),
        ValueOption(
            ["--sleep"],
            type=parse_duration,
            metavar="DURATION",
            help="Longest pause between looks at an empty queue, such as 3 or 500ms. Default 0.5, "
            "at least 20ms.",
        ),
        click.Option(["--once"], is_flag=True, help="Process one job, then stop."),
        click.Option(["--stop-when-empty"], is_flag=True, help="Stop when the queue is empty."),
        click.Option(["--quiet"], is_flag=True, help="Don't print a line for each job."),
        ValueOption(
            ["--metrics-port"],
            type=click.IntRange(0, 65535),
            help="Serve this worker's metrics on this port, for Prometheus.",
        ),
        ValueOption(
            ["--metrics-host"],
            default="127.0.0.1",
            show_default=True,
            help="Address to serve the metrics on, such as 0.0.0.0 in a container.",
        ),
        RELOAD_OPTION,
    )

    tick_process = "queue"

    def with_ticks(self, c: ConsoleContext) -> bool:
        """Long-running workers run ticks; one-shot (--once/--stop-when-empty) runs do not."""
        return not (c.params["once"] or c.params["stop_when_empty"])

    async def handle(self, c: ConsoleContext) -> int:
        manager = c.require_service("queue", "Queue manager")
        queues = tuple(q.strip() for q in (c.params["queue"] or "").split(",") if q.strip()) or (
            manager.default_queue,
        )
        shutdown_timeout: float | None = c.params["shutdown_timeout"]
        if shutdown_timeout is None:
            server_cfg = getattr(getattr(c.app, "config", None), "server", None)
            raw_cfg_timeout = getattr(server_cfg, "shutdown_timeout", None)
            shutdown_timeout = float(raw_cfg_timeout) if raw_cfg_timeout is not None else None
        metrics_port: int | None = c.params["metrics_port"]
        if metrics_port is not None and c.app.metrics is None:
            c.error("Metrics are off. Set METRICS_ENABLED=true to use --metrics-port.")
            return 1
        if self.with_ticks(c):  # a one-shot run would repeat the warnings every time
            await warn_about_state(c.app)
        stop_event = getattr(c.app, "stop_event", None)
        worker = Worker(
            manager,
            queues=queues or ("default",),
            connection=c.params["connection"],
            concurrency=c.params["concurrency"],
            max_jobs=c.params["max_jobs"],
            once=c.params["once"],
            stop_when_empty=c.params["stop_when_empty"],
            stop_event=stop_event,
            log_jobs=not c.params["quiet"],
            shutdown_timeout=shutdown_timeout,
            max_sleep=0.5 if c.params["sleep"] is None else c.params["sleep"],
        )
        if not c.params["quiet"]:
            connection = c.params["connection"] or manager.default_connection
            c.info(f"Processing jobs from {', '.join(queues)} on the {connection} connection.")
        async with contextlib.AsyncExitStack() as stack:
            stack.enter_context(stop_on_signals(stop_event))
            if metrics_port is not None:
                from karu.metrics._server import serve_metrics

                host: str = c.params["metrics_host"]
                try:
                    url = await stack.enter_async_context(
                        serve_metrics(c.app, host=host, port=metrics_port)
                    )
                except OSError as exc:
                    reason = str(exc) or "the server didn't start in time"
                    c.error(f"Can't serve metrics on {url_host(host)}:{metrics_port}: {reason}")
                    return 1
                c.info(f"Serving metrics at {url}")
            processed = await worker.run()
        if worker.failed_count or worker.released_count:
            parts = [f"Processed {worker.succeeded_count} job(s)"]
            if worker.released_count:
                parts.append(f"{worker.released_count} released")
            if worker.failed_count:
                parts.append(f"{worker.failed_count} failed")
            summary = ", ".join(parts) + "."
            if worker.failed_count:
                c.warning(summary)
            else:
                c.info(summary)
        else:
            c.info(f"Processed {processed} job(s).")
        return 0


class QueueStatusCommand:
    """Show what every queue has to do."""

    name = "queue:status"
    description = "Show how many jobs wait, are delayed, run and failed."
    params = (
        ValueOption(["--connection"], help="Only this queue connection."),
        click.Option(["--json"], is_flag=True, help="Print JSON."),
    )

    async def handle(self, c: ConsoleContext) -> int:
        manager = c.require_service("queue", "Queue manager")
        only = c.params["connection"]
        names = manager.driver_names() if only is None else (only,)
        queues: list[dict[str, Any]] = []
        failed: dict[str, int] = {}
        problems: dict[str, str] = {}
        silent = [n for n in names if not callable(getattr(manager.use(n), "counts", None))]
        for name in names:
            try:
                queues += await _queues_of(manager, name)
                if isinstance(manager.use(name), Failer):
                    failed[name] = await manager.failed_count(connection=name)
            except service_errors() as exc:
                problems[name] = f"{type(exc).__name__}: {printable(str(exc))}"
        if c.params["json"]:
            c.echo_raw(encode_json_str({"queues": queues, "failed": failed, "problems": problems}))
            return 1 if problems else 0
        if queues:
            c.table(
                ("Connection", "Queue", "Waiting", "Delayed", "Running", "Oldest waits for"),
                [_status_row(row) for row in queues],
                title="Queues",
            )
        elif not problems and len(silent) < len(names):
            c.info("No jobs are waiting.")
        if silent:
            c.info(f"Can't tell what waits on: {', '.join(silent)}.")
        for name, count in failed.items():
            if count:
                command = "queue:failed"
                if name != manager.default_connection:
                    command += f" --connection={name}"
                c.warning(f"{count} failed job(s) on {name}. Run {command} to see them.")
        for name, problem in problems.items():
            c.error(f"The connection {name} doesn't answer: {problem}")
        return 1 if problems else 0


async def _queues_of(manager: Any, connection: str) -> list[dict[str, Any]]:
    """What each queue of a connection has to do. Empty if its driver can't tell."""
    if not callable(getattr(manager.use(connection), "counts", None)):
        return []
    since = await manager.waiting_since(connection=connection)
    counts = await manager.counts(connection=connection)
    if connection == manager.default_connection:
        counts.setdefault(manager.default_queue, QueueCounts())
    rows = []
    for queue, count in sorted(counts.items()):
        oldest = since.get(queue)
        waits = None if oldest is None else max(0, int((now() - oldest).total_seconds()))
        rows.append(
            {"connection": connection, "queue": queue, **asdict(count), "oldest_seconds": waits}
        )
    return rows


def _status_row(row: dict[str, Any]) -> tuple[str, ...]:
    waits = row["oldest_seconds"]
    return (
        printable(row["connection"]),
        printable(row["queue"]),
        *(str(row[kind]) for kind in ("waiting", "delayed", "running")),
        "-" if waits is None else str(timedelta(seconds=waits)),
    )


class QueueFailedCommand:
    """List failed jobs stored on the queue connection."""

    name = "queue:failed"
    description = "List the newest failed queue jobs."
    params = (
        _CONNECTION,
        click.Option(
            ["--limit"],
            type=click.IntRange(min=1),
            help=f"How many to show. The default is {_FAILED_LIMIT}, or all with --json.",
        ),
        click.Option(["--json"], is_flag=True, help="Print JSON."),
    )

    async def handle(self, c: ConsoleContext) -> int:
        manager = c.require_service("queue", "Queue manager")
        connection = c.params["connection"]
        as_json = c.params["json"]
        drv = manager.use(connection)
        if not isinstance(drv, Failer):
            if as_json:
                c.echo_raw(encode_json_str([]))
                return 0
            c.info("Selected queue connection does not store failed jobs.")
            return 0
        limit = c.params["limit"] or (None if as_json else _FAILED_LIMIT)
        stored = await manager.failed_jobs(limit=limit, connection=connection)
        jobs = [_shown(c, job) for job in stored]
        if as_json:
            c.echo_raw(encode_json_str(format_failed_records(jobs)))
            return 0
        if not jobs:
            c.info("No failed jobs.")
            return 0
        c.table(
            ("UUID", "Job", "Connection", "Queue", "Exception", "Failed At"),
            format_failed_table_rows(jobs),
            title="Failed Jobs",
            no_wrap_columns=("UUID", "Job", "Failed At"),
        )
        if (
            len(jobs) == limit
            and (total := await manager.failed_count(connection=connection)) > limit
        ):
            c.info(f"These are the newest {limit} of {total}. Show more with --limit.")
        c.info("Run queue:show UUID for a job's full error.")
        return 0


class QueueShowCommand:
    """Show one failed job with its whole traceback."""

    name = "queue:show"
    description = "Show a failed queue job with its arguments and traceback, without secrets."
    params = (click.Argument(["uuid"]), _CONNECTION)

    async def handle(self, c: ConsoleContext) -> int:
        manager = c.require_service("queue", "Queue manager")
        fail_uuid: str = c.params["uuid"]
        drv = manager.use(c.params["connection"])
        if not isinstance(drv, Failer):
            c.error("Selected queue connection does not support failed job storage.")
            return 1
        stored = await manager.find_failed(fail_uuid, connection=c.params["connection"])
        if stored is None:
            c.error(f"Failed job {fail_uuid} not found.")
            return 1
        job = _shown(c, stored)
        arguments = encode_json_str(job.arguments)
        if job.is_from_karu:
            arguments = "not shown, because Karu's own jobs can have private links in them"
        c.echo_raw(f"Job:        {job.job_name or '-'}")
        c.echo_raw(f"Job ID:     {job.job_id or '-'}")
        c.echo_raw(f"Arguments:  {printable(arguments)}")
        c.echo_raw(f"Attempts:   {job.attempts}")
        if job.request_id is not None:
            c.echo_raw(f"Request ID: {job.request_id}")
        c.echo_raw(f"Connection: {job.connection}")
        c.echo_raw(f"Queue:      {job.queue}")
        c.echo_raw(f"Failed at:  {format_failed_at(job.failed_at)}")
        c.echo_raw(f"\n{job.exception}")
        return 0


class QueueRetryCommand:
    """Retry a failed job by UUID or retry all failed jobs."""

    name = "queue:retry"
    description = "Queue a failed job again: give its UUID from queue:failed, or 'all'."
    params = (click.Argument(["uuid"], metavar="UUID|all"), _CONNECTION)

    async def handle(self, c: ConsoleContext) -> int:
        manager = c.require_service("queue", "Queue manager")
        target: str = c.params["uuid"]
        connection = c.params["connection"]
        drv = manager.use(connection)
        if not isinstance(drv, Failer):
            c.error("Selected queue connection does not support failed job storage.")
            return 1
        targets = (
            [str(rec["uuid"]) for rec in await drv.failed_jobs()] if target == "all" else [target]
        )
        requeued = 0
        for fail_uuid in targets:
            try:
                await manager.retry_failed(fail_uuid, connection=connection)
            except QueueError as exc:
                c.error(str(exc))
            else:
                requeued += 1
        if target == "all":
            c.info(f"Requeued {requeued} failed job(s).")
        elif requeued:
            c.info(f"Requeued failed job {target}.")
        return 0 if requeued == len(targets) else 1


class QueueForgetCommand:
    """Delete a single failed job record by UUID."""

    name = "queue:forget"
    description = "Delete a failed queue job record."
    params = (click.Argument(["uuid"]), _CONNECTION)

    async def handle(self, c: ConsoleContext) -> int:
        manager = c.require_service("queue", "Queue manager")
        fail_uuid: str = c.params["uuid"]
        connection = c.params["connection"]
        drv = manager.use(connection)
        if not isinstance(drv, Failer):
            c.error("Selected queue connection does not support failed job storage.")
            return 1
        removed = await drv.forget_failed(fail_uuid)
        if not removed:
            c.error(f"Failed job {fail_uuid} not found.")
            return 1
        c.info(f"Forgot failed job {fail_uuid}.")
        return 0


class QueueFlushCommand:
    """Delete all failed job records."""

    name = "queue:flush"
    description = "Flush all failed queue jobs."
    params = (_CONNECTION,)

    async def handle(self, c: ConsoleContext) -> int:
        manager = c.require_service("queue", "Queue manager")
        connection = c.params["connection"]
        drv = manager.use(connection)
        if not isinstance(drv, Failer):
            c.error("Selected queue connection does not support failed job storage.")
            return 1
        count = await drv.flush_failed()
        c.info(f"Flushed {count} failed job(s).")
        return 0


class QueueClearCommand:
    """Clear all pending jobs from a queue (requires confirmation in production)."""

    name = "queue:clear"
    description = "Delete all jobs from the specified queue."
    params = (
        ValueOption(["--queue"], help="Queue to clear, if not the default (QUEUE_DEFAULT)."),
        _CONNECTION,
    )

    async def handle(self, c: ConsoleContext) -> int:
        manager = c.require_service("queue", "Queue manager")
        if not c.confirm_to_proceed(
            "Application is in production. Really clear all jobs from the queue?"
        ):
            return 1
        queue_name = c.params["queue"] or manager.default_queue
        connection = c.params["connection"]
        drv = manager.use(connection)
        if not isinstance(drv, Sizer):
            c.error("Selected queue connection does not support clearing.")
            return 1
        removed = await drv.clear(queue_name)
        c.info(f"Cleared {removed} job(s) from queue '{queue_name}'.")
        return 0
