"""Console commands for queue workers, failed jobs and clearing."""

from __future__ import annotations

from typing import Any

from karu._internal.json import encode_json_str
from karu._internal.scope import get_attr_without_masking
from karu._internal.signals import stop_on_signals
from karu.config.env import parse_duration
from karu.console._args import flag_value, has_flag, positional_args
from karu.console.command import ConsoleContext
from karu.queue._failed_fmt import format_failed_records, format_failed_table_rows
from karu.queue.contracts import Failer, QueueError, Sizer
from karu.queue.worker import Worker

__all__ = [
    "QueueClearCommand",
    "QueueFailedCommand",
    "QueueFlushCommand",
    "QueueForgetCommand",
    "QueueRetryCommand",
    "QueueWorkCommand",
]


_VALUE_FLAGS = (
    "--queue",
    "--connection",
    "--max-jobs",
    "--concurrency",
    "--shutdown-timeout",
)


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
    usage = (
        "queue:work [--queue=<name>] [--connection=<name>] "
        "[--max-jobs=<n>] [--concurrency=1] [--shutdown-timeout=<sec>] "
        "[--once] [--stop-when-empty] [--quiet]"
    )

    tick_process = "queue"

    def with_ticks(self, c: ConsoleContext) -> bool:
        """Long-running workers run ticks; one-shot (--once/--stop-when-empty) runs do not."""
        return not (
            c.options.get("once")
            or c.options.get("stop_when_empty")
            or has_flag(c.args, "--once")
            or has_flag(c.args, "--stop-when-empty")
        )

    async def handle(self, c: ConsoleContext) -> int:
        manager = _get_queue(c)
        if manager is None:
            return 1
        once = bool(c.options.get("once") or has_flag(c.args, "--once"))
        stop_when_empty = bool(
            c.options.get("stop_when_empty") or has_flag(c.args, "--stop-when-empty")
        )
        queue_arg = flag_value(c.args, "--queue") or c.options.get("queue") or manager.default_queue
        queues = tuple(q.strip() for q in str(queue_arg).split(",") if q.strip()) or (
            manager.default_queue,
        )
        connection = flag_value(c.args, "--connection") or c.options.get("connection")
        max_jobs_raw = flag_value(c.args, "--max-jobs") or c.options.get("max_jobs")
        conc_raw = flag_value(c.args, "--concurrency") or c.options.get("concurrency") or 1
        timeout_raw = flag_value(c.args, "--shutdown-timeout")
        if timeout_raw is None:
            timeout_raw = c.options.get("shutdown_timeout")
        try:
            max_jobs = int(max_jobs_raw) if max_jobs_raw is not None else None
            concurrency = int(conc_raw)
        except ValueError:
            c.error("Invalid integer option for --max-jobs or --concurrency.")
            return 1
        if timeout_raw is not None:
            try:
                shutdown_timeout: float | None = parse_duration(str(timeout_raw))
            except ValueError:
                c.error("Invalid duration option for --shutdown-timeout.")
                return 1
        else:
            server_cfg = getattr(getattr(c.app, "config", None), "server", None)
            raw_cfg_timeout = getattr(server_cfg, "shutdown_timeout", None)
            shutdown_timeout = float(raw_cfg_timeout) if raw_cfg_timeout is not None else None
        stop_event = getattr(c.app, "stop_event", None)
        quiet = bool(c.options.get("quiet") or has_flag(c.args, "--quiet"))
        worker = Worker(
            manager, queues=queues, connection=connection, concurrency=concurrency,
            max_jobs=max_jobs, once=once, stop_when_empty=stop_when_empty, stop_event=stop_event,
            log_jobs=not quiet, shutdown_timeout=shutdown_timeout,
        )  # fmt: skip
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
    usage = "queue:failed [--connection=<name>] [--json]"

    async def handle(self, c: ConsoleContext) -> int:
        manager = _get_queue(c)
        if manager is None:
            return 1
        connection = flag_value(c.args, "--connection") or c.options.get("connection")
        as_json = bool(c.options.get("json") or has_flag(c.args, "--json"))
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
    usage = "queue:retry <uuid|all> [--connection=<name>]"

    async def handle(self, c: ConsoleContext) -> int:
        manager = _get_queue(c)
        if manager is None:
            return 1
        pos = positional_args(c.args, value_flags=_VALUE_FLAGS)
        if not pos:
            c.error("Usage: queue:retry <uuid|all>")
            return 1
        target = pos[0]
        connection = flag_value(c.args, "--connection") or c.options.get("connection")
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
    usage = "queue:forget <uuid> [--connection=<name>]"

    async def handle(self, c: ConsoleContext) -> int:
        manager = _get_queue(c)
        if manager is None:
            return 1
        pos = positional_args(c.args, value_flags=_VALUE_FLAGS)
        if not pos:
            c.error("Usage: queue:forget <uuid>")
            return 1
        connection = flag_value(c.args, "--connection") or c.options.get("connection")
        drv = manager.use(connection)
        if not isinstance(drv, Failer):
            c.error("Selected queue connection does not support failed job storage.")
            return 1
        removed = await drv.forget_failed(pos[0])
        if not removed:
            c.error(f"Failed job {pos[0]} not found.")
            return 1
        c.info(f"Forgot failed job {pos[0]}.")
        return 0


class QueueFlushCommand:
    """Delete all failed job records."""

    name = "queue:flush"
    description = "Flush all failed queue jobs."
    usage = "queue:flush [--connection=<name>]"

    async def handle(self, c: ConsoleContext) -> int:
        manager = _get_queue(c)
        if manager is None:
            return 1
        connection = flag_value(c.args, "--connection") or c.options.get("connection")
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
    usage = "queue:clear [--queue=<name>] [--connection=<name>] [--force]"

    async def handle(self, c: ConsoleContext) -> int:
        manager = _get_queue(c)
        if manager is None:
            return 1
        if not c.confirm_to_proceed(
            "Application is in production. Really clear all jobs from the queue?"
        ):
            return 1
        queue_name = (
            flag_value(c.args, "--queue") or c.options.get("queue") or manager.default_queue
        )
        connection = flag_value(c.args, "--connection") or c.options.get("connection")
        drv = manager.use(connection)
        if not isinstance(drv, Sizer):
            c.error("Selected queue connection does not support clearing.")
            return 1
        removed = await drv.clear(str(queue_name))
        c.info(f"Cleared {removed} job(s) from queue '{queue_name}'.")
        return 0
