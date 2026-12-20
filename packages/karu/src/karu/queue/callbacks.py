"""JSON-encoded, startup-allowlisted batch and chain callbacks (cross-process safe).

A callback is stored with the batch record (or the chain envelope) as JSON, so any
worker process can run it. Two forms are accepted, both resolved only through the
per-manager ``JobRegistry`` allowlist (never pickled, never imported dynamically):

* a **registered function** (``Options.jobs`` / ``registrar.jobs`` /
  ``queue.register_callback``), stored as ``{"fn": name}`` and invoked inline by the
  worker that settles the batch or chain;
* an **instance of a registered job class**, stored as ``{"job": name, "payload": {...}}``
  and dispatched as an ordinary queued job (so it gets the usual retries).
"""

from __future__ import annotations

import inspect
from collections.abc import Mapping, Sequence
from typing import Any

from karu.queue._report import report_queue_error
from karu.queue.contracts import QueueError

__all__ = [
    "BATCH_STAGES",
    "as_callback_list",
    "callback_accepts_error",
    "describe_callback",
    "encode_batch_callbacks",
    "encode_callback",
    "run_callbacks",
    "settle_batch_outcome",
]

BATCH_STAGES: tuple[str, ...] = ("then", "catch", "finally")


def describe_callback(cb: Any) -> str:
    """Return a human-readable label for a callback in error messages."""
    name = getattr(cb, "__qualname__", None) or type(cb).__qualname__
    module = getattr(cb, "__module__", None) or type(cb).__module__
    return f"{module}.{name}"


def encode_callback(registry: Any, cb: Any, *, where: str) -> dict[str, Any]:
    """Encode one callback as JSON via the allowlist or fail fast with a clear QueueError."""
    if cb is None:
        raise QueueError(f"{where} callback must not be None.")
    if not inspect.isclass(cb) and not inspect.isroutine(cb):
        try:
            job_name, payload = registry.serialize(cb)
        except Exception:
            job_name = None
        else:
            return {"job": job_name, "payload": payload}
    fn_name = registry.function_name(cb) if callable(cb) else None
    if fn_name is not None:
        return {"fn": fn_name}
    raise QueueError(
        f"{where} callback {describe_callback(cb)!r} is not registered. Callbacks are stored "
        "with the batch/chain and run on whichever worker process settles it, so they must be "
        "allowlisted at startup: register the function with Options.jobs / registrar.jobs(...) "
        "or queue.register_callback(fn, name=...), or pass an instance of a registered job "
        "class. Unregistered lambdas and closures cannot cross processes."
    )


def encode_batch_callbacks(
    registry: Any, callbacks: Mapping[str, Sequence[Any]]
) -> dict[str, list[dict[str, Any]]]:
    """Encode then/catch/finally callback lists for storage in batch options."""
    encoded: dict[str, list[dict[str, Any]]] = {}
    for stage in BATCH_STAGES:
        items = [
            encode_callback(registry, cb, where=f"Batch {stage}") for cb in callbacks.get(stage, ())
        ]
        if items:
            encoded[stage] = items
    return encoded


def callback_accepts_error(fn: Any, base_args: int) -> bool:
    """Return True if ``fn`` accepts one more positional argument than ``base_args``."""
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return False
    positional = 0
    for p in params:
        if p.kind is inspect.Parameter.VAR_POSITIONAL:
            return True
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD):
            positional += 1
    return positional > base_args


async def run_callbacks(
    manager: Any,
    specs: Sequence[Mapping[str, Any]],
    args: tuple[Any, ...],
    *,
    error: BaseException | None = None,
    where: str,
    connection: str | None = None,
    queue: str | None = None,
) -> None:
    """Run encoded callbacks: functions inline (errors logged), jobs dispatched to the queue."""
    for spec in specs:
        try:
            if "fn" in spec:
                fn = manager.registry.resolve_function(str(spec["fn"]))
                call_args = (
                    (*args, error)
                    if error is not None and callback_accepts_error(fn, len(args))
                    else args
                )
                result = fn(*call_args)
                if inspect.isawaitable(result):
                    await result
            elif "job" in spec:
                raw_payload = spec.get("payload")
                payload = dict(raw_payload) if isinstance(raw_payload, Mapping) else {}
                job_obj = manager.registry.deserialize(str(spec["job"]), payload)
                await manager.dispatch(
                    job_obj, connection=connection, queue=queue, after_commit=False
                )
            else:
                raise QueueError(f"Malformed {where} callback record: {dict(spec)!r}.")
        except Exception as exc:
            await report_queue_error(
                manager,
                "queue.callback.failed",
                exc,
                callback=str(spec.get("fn") or spec.get("job")),
                where=where,
            )


def as_callback_list(value: Any) -> list[Any]:
    """Normalize ``None`` / one callback / a sequence of callbacks into a list."""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [cb for cb in value if cb is not None]
    return [value]


async def settle_batch_outcome(manager: Any, outcome: Any, *, error: BaseException | None) -> None:
    """Run catch/then/finally callbacks stored in the batch options for claimed transitions."""
    batch = outcome.batch
    raw = batch.options.get("callbacks")
    stored: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    conn_raw, queue_raw = batch.options.get("connection"), batch.options.get("queue")
    connection = str(conn_raw) if isinstance(conn_raw, str) else None
    queue = str(queue_raw) if isinstance(queue_raw, str) else None

    async def _run(stage: str, err: BaseException | None = None) -> None:
        specs = stored.get(stage)
        if isinstance(specs, Sequence) and specs:
            await run_callbacks(
                manager,
                [s for s in specs if isinstance(s, Mapping)],
                (batch,),
                error=err,
                where=f"Batch {stage}",
                connection=connection,
                queue=queue,
            )

    if outcome.first_failure:
        await _run("catch", error)
    if outcome.finished_now:
        if batch.failed_jobs == 0 and not batch.cancelled():
            await _run("then")
        await _run("finally")
