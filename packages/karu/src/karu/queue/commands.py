"""Console commands for queue workers, failed jobs, clearing, and make:job."""

from __future__ import annotations

from typing import Any

import click

from karu._internal.fs import resolve_app_root
from karu._internal.json import encode_json_str
from karu._internal.scope import get_attr_without_masking
from karu._internal.signals import stop_on_signals
from karu.config.env import parse_duration
from karu.console._click import ValueOption
from karu.console.command import ConsoleContext
from karu.queue._failed_fmt import format_failed_records, format_failed_table_rows
from karu.queue._make_job import camel_to_snake, scaffold_job_file
from karu.queue.contracts import Failer, QueueError, Sizer
from karu.queue.worker import Worker
from karu.scaffold._make_base import display_path, make_params, target_dir
from karu.scaffold._registry import register_class

__all__ = [
    "MakeJobCommand",
    "QueueClearCommand",
    "QueueFailedCommand",
    "QueueFlushCommand",
    "QueueForgetCommand",
    "QueueRetryCommand",
    "QueueWorkCommand",
]


_CONNECTION = ValueOption(["--connection"], help="Queue connection, if not the default.")


def _get_queue(c: ConsoleContext) -> Any | None:
    queue = get_attr_without_masking(c.app, "queue") if c.app is not None else None
    if queue is None:
        c.error("Queue manager is not configured on this app.")
        return None
    return queue


class QueueWorkCommand:
    """Run the async queue worker loop."""

    name = "queue:work"
    description = "Process jobs from the queue."
    params = (
        ValueOption(
            ["--queue"],
            default="default",
            show_default=True,
            help="Queue names, separated by commas, most important first.",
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
            help="How long to wait for running jobs, such as 30 or 1m (SERVER_SHUTDOWN_TIMEOUT).",
        ),
        click.Option(["--once"], is_flag=True, help="Process one job, then stop."),
        click.Option(["--stop-when-empty"], is_flag=True, help="Stop when the queue is empty."),
        click.Option(["--quiet"], is_flag=True, help="Don't print a line for each job."),
    )

    tick_process = "queue"

    def with_ticks(self, c: ConsoleContext) -> bool:
        """Long-running workers run ticks; one-shot (--once/--stop-when-empty) runs do not."""
        return not (c.params["once"] or c.params["stop_when_empty"])

    async def handle(self, c: ConsoleContext) -> int:
        manager = _get_queue(c)
        if manager is None:
            return 1
        queues = tuple(q.strip() for q in c.params["queue"].split(",") if q.strip())
        shutdown_timeout: float | None = c.params["shutdown_timeout"]
        if shutdown_timeout is None:
            server_cfg = getattr(getattr(c.app, "config", None), "server", None)
            raw_cfg_timeout = getattr(server_cfg, "shutdown_timeout", None)
            shutdown_timeout = float(raw_cfg_timeout) if raw_cfg_timeout is not None else None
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
        )
        with stop_on_signals(stop_event):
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


class QueueFailedCommand:
    """List failed jobs stored on the queue connection."""

    name = "queue:failed"
    description = "List all failed queue jobs."
    params = (_CONNECTION, click.Option(["--json"], is_flag=True, help="Print JSON."))

    async def handle(self, c: ConsoleContext) -> int:
        manager = _get_queue(c)
        if manager is None:
            return 1
        connection = c.params["connection"]
        as_json = c.params["json"]
        drv = manager.use(connection)
        if not isinstance(drv, Failer):
            if as_json:
                c.echo_raw(encode_json_str([]))
                return 0
            c.info("Selected queue connection does not store failed jobs.")
            return 0
        rows = await drv.failed_jobs()
        if as_json:
            c.echo_raw(encode_json_str(format_failed_records(rows)))
            return 0
        if not rows:
            c.info("No failed jobs.")
            return 0
        c.table(
            ("UUID", "Job", "Connection", "Queue", "Exception", "Failed At"),
            format_failed_table_rows(rows),
            title="Failed Jobs",
            no_wrap_columns=("UUID", "Job", "Failed At"),
        )
        return 0


class QueueRetryCommand:
    """Retry a failed job by UUID or retry all failed jobs."""

    name = "queue:retry"
    description = "Retry a failed queue job (UUID or 'all')."
    params = (click.Argument(["uuid"], metavar="UUID|all"), _CONNECTION)

    async def handle(self, c: ConsoleContext) -> int:
        manager = _get_queue(c)
        if manager is None:
            return 1
        target: str = c.params["uuid"]
        connection = c.params["connection"]
        drv = manager.use(connection)
        if not isinstance(drv, Failer):
            c.error("Selected queue connection does not support failed job storage.")
            return 1
        targets = (
            [str(rec["uuid"]) for rec in await drv.failed_jobs()] if target == "all" else [target]
        )
        for fail_uuid in targets:
            try:
                await manager.retry_failed(fail_uuid, connection=connection)
            except QueueError as exc:
                c.error(str(exc))
                return 1
        msg = (
            f"Requeued {len(targets)} failed job(s)."
            if target == "all"
            else f"Requeued failed job {target}."
        )
        c.info(msg)
        return 0


class QueueForgetCommand:
    """Delete a single failed job record by UUID."""

    name = "queue:forget"
    description = "Delete a failed queue job record."
    params = (click.Argument(["uuid"]), _CONNECTION)

    async def handle(self, c: ConsoleContext) -> int:
        manager = _get_queue(c)
        if manager is None:
            return 1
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
        manager = _get_queue(c)
        if manager is None:
            return 1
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
        ValueOption(["--queue"], default="default", show_default=True, help="Queue name."),
        _CONNECTION,
    )

    async def handle(self, c: ConsoleContext) -> int:
        manager = _get_queue(c)
        if manager is None:
            return 1
        if not c.confirm_to_proceed(
            "Application is in production. Really clear all jobs from the queue?"
        ):
            return 1
        queue_name = c.params["queue"]
        connection = c.params["connection"]
        drv = manager.use(connection)
        if not isinstance(drv, Sizer):
            c.error("Selected queue connection does not support clearing.")
            return 1
        removed = await drv.clear(queue_name)
        c.info(f"Cleared {removed} job(s) from queue '{queue_name}'.")
        return 0


class MakeJobCommand:
    """Scaffold a new JSON-serializable queue job class under app/jobs/."""

    name = "make:job"
    with_startup_hooks = False
    description = "Create a new queue job class."
    params = make_params()

    async def handle(self, c: ConsoleContext) -> int:
        name: str = c.params["name"]
        default_dir = resolve_app_root(c.app) / "app" / "jobs"
        directory = target_dir(c, default_dir)
        try:
            path = scaffold_job_file(name, directory)
        except (ValueError, FileExistsError) as exc:
            c.error(str(exc))
            return 1
        c.info(f"Created {display_path(path, c)}")
        stem = camel_to_snake(name)
        if directory.resolve() == default_dir.resolve() and register_class(
            directory, "JOBS", package="app.jobs", stem=stem, name=name
        ):
            c.info(f"Registered it in {display_path(directory / '__init__.py', c)}")
            return 0
        c.info(f"Register it: Options(jobs=({name},)) (from app.jobs.{stem} import {name})")
        return 0
