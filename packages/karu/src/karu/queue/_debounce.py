"""Debounced jobs: keep only the latest of several dispatches, with its state in the cache.

Each group has one cache entry holding the id of its latest dispatch and when its oldest pending
dispatch was made. A worker runs a job only while it is still the latest dispatch of its group.
The entry stays after the job starts, so an older dispatch that is delivered late is still dropped.
"""

from __future__ import annotations

import hashlib
from dataclasses import replace
from typing import Any

from karu._internal.json import encode_json_str
from karu.queue._job_options import job_options_of
from karu.queue.contracts import JobEnvelope, QueueError, now_ts

__all__ = ["apply_debounce", "claim_debounced", "debounce_key_for", "restore_debounce"]

# How long a group is remembered beyond its window. A job that waits longer than this in a backed-up
# queue runs even if it was superseded: better one extra run than a lost one.
_RETENTION_SECONDS = 86400.0
_MAX_SWAPS = 100


def debounce_key_for(job_obj: Any, job_name: str) -> str:
    """Return the cache key of the job's debounce group."""
    custom = getattr(job_obj, "debounce_id", None)
    group = custom() if callable(custom) else custom
    raw = encode_json_str([job_name] if group is None else [job_name, str(group)])
    return f"karu:q:debounce:{hashlib.sha256(raw.encode('utf-8')).hexdigest()}"


# The state is one string, because Redis compares a decoded float with less precision than Python.
def _encode(latest_id: str, pending_since: float | None) -> str:
    return f"{latest_id}|{'' if pending_since is None else repr(pending_since)}"


def _decode(state: Any) -> tuple[str | None, float | None]:
    if not isinstance(state, str) or "|" not in state:
        return None, None
    latest_id, _, since = state.partition("|")
    return latest_id, float(since) if since else None


async def apply_debounce(
    manager: Any, job_obj: Any, envelope: JobEnvelope, *, driver: Any
) -> tuple[JobEnvelope, tuple[str, Any]]:
    """Make ``envelope`` its group's latest dispatch and set when it becomes available.

    Returns the envelope and an undo token for ``restore_debounce``, for when the push fails.
    """
    key = envelope.debounce_key
    if key is None:
        raise ValueError("The envelope has no debounce key.")
    manager.require_shared_cache(driver, "Debounced jobs")
    max_wait = job_options_of(job_obj)["max_wait"]
    window = max(0.0, envelope.available_at - envelope.created_at)
    ttl = max(window, max_wait or 0.0) + _RETENTION_SECONDS
    for _ in range(_MAX_SWAPS):
        previous = await manager.cache.get(key)
        now = now_ts(manager.clock)
        _, since = _decode(previous)
        since = now if since is None else since
        available_at = now + window
        if max_wait is not None:
            available_at = max(now, min(available_at, since + max_wait))
        state = _encode(envelope.id, since)
        if await manager.cache.compare_and_swap(key, previous, state, ttl):
            return replace(envelope, available_at=available_at), (state, previous)
    raise QueueError(f"Could not record the debounced job {envelope.job_name!r}: too much traffic.")


async def restore_debounce(manager: Any, envelope: JobEnvelope, undo: tuple[str, Any]) -> None:
    """Undo ``apply_debounce`` after a failed push, unless a newer dispatch took over."""
    state, previous = undo
    await manager.cache.compare_and_swap(
        envelope.debounce_key, state, previous, 2 * _RETENTION_SECONDS
    )


async def claim_debounced(manager: Any, envelope: JobEnvelope) -> bool:
    """Return whether the worker should run ``envelope``; False when a newer dispatch exists."""
    key = envelope.debounce_key
    if key is None:
        return True
    if manager.cache is None:
        raise QueueError("Debounced jobs require a cache store on QueueManager.")
    for _ in range(_MAX_SWAPS):
        state = await manager.cache.get(key)
        latest_id, since = _decode(state)
        if latest_id is None:
            return True
        if latest_id != envelope.id:
            return False
        if since is None:
            return True  # a retry of the surviving job
        # The next dispatch starts a new max_wait period.
        if await manager.cache.compare_and_swap(
            key, state, _encode(envelope.id, None), 2 * _RETENTION_SECONDS
        ):
            return True
    raise QueueError(f"Could not claim the debounced job {envelope.job_name!r}: too much traffic.")
