"""Console commands for queue workers, failed jobs, clearing, and make:job."""

from __future__ import annotations

import asyncio
import re
import signal
from pathlib import Path
from typing import Any

from karu._internal.json import encode_json_str
from karu.console.command import ConsoleContext
from karu.queue._failed_fmt import format_failed_records, format_failed_table_rows
from karu.queue.contracts import Failer, Sizer
from karu.queue.worker import Worker

__all__ = [
    "MakeJobCommand",
    "QueueClearCommand",
    "QueueFailedCommand",
    "QueueFlushCommand",
    "QueueForgetCommand",
    "QueueRetryCommand",
    "QueueWorkCommand",
]

_JOB_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")


def _flag_value(args: tuple[str, ...], flag: str) -> str | None:
    prefix = f"{flag}="
    for idx, arg in enumerate(args):
        if arg == flag and idx + 1 < len(args):
            return args[idx + 1]
        if arg.startswith(prefix):
            return arg[len(prefix) :]
    return None


def _positional_args(args: tuple[str, ...]) -> list[str]:
    result: list[str] = []
    skip_next = False
    flags_with_value = {"--queue", "--connection", "--max-jobs", "--concurrency", "--dir"}
    for arg in args:
        if skip_next:
            skip_next = False
            continue
        if arg in flags_with_value:
            skip_next = True
            continue
        if arg.startswith("-"):
            continue
        result.append(arg)
    return result


def _get_queue(c: ConsoleContext) -> Any | None:
    queue = getattr(c.app, "queue", None) if c.app is not None else None
    if queue is None:
        c.error("Queue manager is not configured on this app.")
        return None
    return queue


def _camel_to_snake(name: str) -> str:
    s1 = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", name)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s1).lower()


class QueueWorkCommand:
    """Run the async queue worker loop."""

    name = "queue:work"
    description = "Process jobs from the queue."

    async def handle(self, c: ConsoleContext) -> int:
        manager = _get_queue(c)
        if manager is None:
            return 1
        once = bool(c.options.get("once") or "--once" in c.args)
        stop_when_empty = bool(c.options.get("stop_when_empty") or "--stop-when-empty" in c.args)
        queue_arg = _flag_value(c.args, "--queue") or c.options.get("queue") or "default"
        queues = tuple(q.strip() for q in str(queue_arg).split(",") if q.strip()) or ("default",)
        connection = _flag_value(c.args, "--connection") or c.options.get("connection")
        max_jobs_raw = _flag_value(c.args, "--max-jobs") or c.options.get("max_jobs")
        conc_raw = _flag_value(c.args, "--concurrency") or c.options.get("concurrency") or 1
        try:
            max_jobs = int(max_jobs_raw) if max_jobs_raw is not None else None
            concurrency = int(conc_raw)
        except ValueError:
            c.error("Invalid integer option for --max-jobs or --concurrency.")
            return 1
        stop_event = getattr(c.app, "stop_event", None)
        worker = Worker(
            manager, queues=queues, connection=connection, concurrency=concurrency,
            max_jobs=max_jobs, once=once, stop_when_empty=stop_when_empty, stop_event=stop_event,
        )  # fmt: skip
        installed: list[signal.Signals] = []
        loop = asyncio.get_running_loop()
        if stop_event is not None:
            for sig in (signal.SIGTERM, signal.SIGINT):
                try:
                    loop.add_signal_handler(sig, stop_event.set)
                    installed.append(sig)
                except (NotImplementedError, RuntimeError, ValueError):
                    continue
        try:
            processed = await worker.run()
        finally:
            for sig in installed:
                loop.remove_signal_handler(sig)
        if worker.failed_count:
            c.warning(f"Processed {worker.succeeded_count} job(s), {worker.failed_count} failed.")
        else:
            c.info(f"Processed {processed} job(s).")
        return 0


class QueueFailedCommand:
    """List failed jobs stored on the queue connection."""

    name = "queue:failed"
    description = "List all failed queue jobs."

    async def handle(self, c: ConsoleContext) -> int:
        manager = _get_queue(c)
        if manager is None:
            return 1
        connection = _flag_value(c.args, "--connection") or c.options.get("connection")
        as_json = bool(c.options.get("json") or "--json" in c.args)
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

    async def handle(self, c: ConsoleContext) -> int:
        manager = _get_queue(c)
        if manager is None:
            return 1
        pos = _positional_args(c.args)
        if not pos:
            c.error("Usage: queue:retry <uuid|all>")
            return 1
        target = pos[0]
        connection = _flag_value(c.args, "--connection") or c.options.get("connection")
        drv = manager.use(connection)
        if not isinstance(drv, Failer):
            c.error("Selected queue connection does not support failed job storage.")
            return 1
        if target == "all":
            records = await drv.failed_jobs()
            for rec in records:
                await manager.retry_failed(str(rec["uuid"]), connection=connection)
            c.info(f"Requeued {len(records)} failed job(s).")
            return 0
        await manager.retry_failed(target, connection=connection)
        c.info(f"Requeued failed job {target}.")
        return 0


class QueueForgetCommand:
    """Delete a single failed job record by UUID."""

    name = "queue:forget"
    description = "Delete a failed queue job record."

    async def handle(self, c: ConsoleContext) -> int:
        manager = _get_queue(c)
        if manager is None:
            return 1
        pos = _positional_args(c.args)
        if not pos:
            c.error("Usage: queue:forget <uuid>")
            return 1
        connection = _flag_value(c.args, "--connection") or c.options.get("connection")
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

    async def handle(self, c: ConsoleContext) -> int:
        manager = _get_queue(c)
        if manager is None:
            return 1
        connection = _flag_value(c.args, "--connection") or c.options.get("connection")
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

    async def handle(self, c: ConsoleContext) -> int:
        manager = _get_queue(c)
        if manager is None:
            return 1
        if not c.confirm_to_proceed(
            "Application is in production. Really clear all jobs from the queue?"
        ):
            return 1
        queue_name = _flag_value(c.args, "--queue") or c.options.get("queue") or "default"
        connection = _flag_value(c.args, "--connection") or c.options.get("connection")
        drv = manager.use(connection)
        if not isinstance(drv, Sizer):
            c.error("Selected queue connection does not support clearing.")
            return 1
        removed = await drv.clear(str(queue_name))
        c.info(f"Cleared {removed} job(s) from queue '{queue_name}'.")
        return 0


class MakeJobCommand:
    """Scaffold a new JSON-serializable queue job class under app/jobs/."""

    name = "make:job"
    description = "Create a new queue job class."

    async def handle(self, c: ConsoleContext) -> int:
        pos = _positional_args(c.args)
        if not pos:
            c.error("Usage: make:job <Name>")
            return 1
        class_name = pos[0]
        if not _JOB_NAME_RE.match(class_name):
            c.error(f"Invalid job name {class_name!r}. Must match ^[A-Za-z][A-Za-z0-9_]{{0,63}}$.")
            return 1
        dir_arg = _flag_value(c.args, "--dir") or c.options.get("dir")
        if dir_arg:
            target_dir = Path(str(dir_arg))
        else:
            root = getattr(getattr(c.app, "env", None), "root", None)
            base = Path(root) if root is not None else Path.cwd()
            target_dir = base / "app" / "jobs"
        target_dir.mkdir(parents=True, exist_ok=True)
        path = target_dir / f"{_camel_to_snake(class_name)}.py"
        if path.exists():
            c.error(f"Job file already exists: {path}")
            return 1
        source = (
            f'"""Queue job: {class_name}."""\n\n'
            "from __future__ import annotations\n\n"
            "from dataclasses import dataclass\n\n"
            "from karu.queue import job\n\n\n"
            "@job\n"
            "@dataclass(slots=True)\n"
            f"class {class_name}:\n"
            '    queue: str = "default"\n\n'
            "    async def handle(self) -> None:\n"
            '        """Execute the job."""\n'
            "        return None\n"
        )
        path.write_text(source, encoding="utf-8")
        c.info(f"Created job {path}")
        return 0
