"""Debounced jobs: keep only the latest of several dispatches, with its state in the cache.

Each group has one cache entry that describes its latest dispatch. A worker drops a job when the
entry names a later dispatch. The entry stays after the job starts, so an older dispatch that is
delivered late is still dropped.

A dispatch is queued first and recorded second (inside a transaction, once it commits). If anything
goes wrong in between, a superseded job may run once too often, but no job is lost.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from typing import Any

from karu._internal.json import encode_json_str
from karu.cache.stores_extra import DiscardStore
from karu.queue._job_options import job_options_of
from karu.queue.contracts import JobEnvelope, QueueError, now_ts

__all__ = ["claim_debounced", "debounce_key_for", "plan_debounce", "record_debounce"]

# How long a group is remembered after its last job was due. A job that waits longer than this in a
# backed-up queue runs even if it was superseded: better one extra run than a lost one.
_RETENTION_SECONDS = 86400.0
# Two dispatches created this close together may be recorded in the wrong order. Beyond it, the
# clocks of two machines probably differ and the one recorded last is the latest.
_REORDER_SECONDS = 1.0
_MAX_SWAPS = 100


def debounce_key_for(job_obj: Any, job_name: str) -> str:
    """Return the cache key of the job's debounce group."""
    custom = getattr(job_obj, "debounce_id", None)
    group = custom() if callable(custom) else custom
    raw = encode_json_str([job_name] if group is None else [job_name, str(group)])
    return f"karu:q:debounce:{hashlib.sha256(raw.encode('utf-8')).hexdigest()}"


@dataclass(frozen=True, slots=True)
class _State:
    latest_id: str
    latest_at: float
    pending_since: float | None
    """When the oldest dispatch still waiting was made; None once the latest one has started."""
    due_until: float
    """When the last job of the group is due, which decides how long the entry must live."""

    def encode(self) -> str:
        # One string, because Redis compares a decoded float with less precision than Python.
        since = "" if self.pending_since is None else repr(self.pending_since)
        return f"{self.latest_id}|{self.latest_at!r}|{since}|{self.due_until!r}"

    def ttl(self, now: float) -> float:
        return max(0.0, self.due_until - now) + _RETENTION_SECONDS


def _decode(raw: Any) -> _State | None:
    if not isinstance(raw, str) or raw.count("|") != 3:
        return None
    latest_id, latest_at, since, due_until = raw.split("|")
    return _State(latest_id, float(latest_at), float(since) if since else None, float(due_until))


def keeps_nothing(cache: Any) -> bool:
    """Return True if the cache is the ``discard`` driver."""
    repo = cache.use() if hasattr(cache, "use") else cache
    return isinstance(getattr(repo, "store", repo), DiscardStore)


async def plan_debounce(
    manager: Any, job_obj: Any, envelope: JobEnvelope, *, driver: Any, replaced: bool = False
) -> JobEnvelope:
    """Return ``envelope`` as it should be queued, with ``max_wait`` applied to its delay.

    Once the group has waited for ``max_wait``, the result has no debounce key: that job runs
    even if newer dispatches arrive before a busy worker gets to it. ``replaced`` marks a job that
    a later one in the same bulk dispatch replaces, so ``max_wait`` doesn't apply to it.
    """
    manager.require_shared_cache(driver, "Debounced jobs")
    if keeps_nothing(manager.cache):
        raise QueueError("Debounced jobs require a cache that stores values, not 'discard'.")
    state = _decode(await manager.cache.get(envelope.debounce_key))
    options = job_options_of(job_obj)
    max_wait = options["max_wait"]
    window = envelope.available_at - envelope.created_at
    # The window went through epoch-sized floats, which are only exact to about a microsecond.
    own_delay = window > options["debounce_for"] + 0.001
    # A dispatch that waited for its transaction counts from the commit.
    now = now_ts(manager.clock)
    envelope = replace(envelope, created_at=now, available_at=now + window)
    if max_wait is None or own_delay or replaced:
        return envelope
    since = now if state is None or state.pending_since is None else state.pending_since
    limit = since + max_wait
    if now >= limit:
        return replace(envelope, available_at=now, debounce_key=None)
    return replace(envelope, available_at=min(envelope.available_at, limit))


async def record_debounce(manager: Any, key: str, envelope: JobEnvelope) -> None:
    """Make the queued ``envelope`` the latest dispatch of its group."""
    now = envelope.created_at
    for _ in range(_MAX_SWAPS):
        raw = await manager.cache.get(key)
        state = _decode(raw)
        pending = None if state is None else state.pending_since
        latest = (envelope.id, now)
        if state is not None:
            if state.latest_id == envelope.id:
                return
            if pending is not None and 0 < state.latest_at - now < _REORDER_SECONDS:
                latest = (state.latest_id, state.latest_at)
        since: float | None = now if pending is None else pending
        if envelope.debounce_key is None and latest[0] == envelope.id:
            since = None  # it runs for sure, so the next dispatch starts a new max_wait period
        due = (
            envelope.available_at if state is None else max(state.due_until, envelope.available_at)
        )
        new = _State(*latest, since, due)
        if await manager.cache.compare_and_swap(key, raw, new.encode(), new.ttl(now)):
            return
    raise QueueError(f"Could not record the debounced job {envelope.job_name!r}: too much traffic.")


async def claim_debounced(manager: Any, envelope: JobEnvelope) -> bool:
    """Return whether the worker should run ``envelope``; False when a newer dispatch exists."""
    key = envelope.debounce_key
    if key is None:
        return True
    if manager.cache is None:
        raise QueueError("Debounced jobs require a cache store on QueueManager.")
    for _ in range(_MAX_SWAPS):
        raw = await manager.cache.get(key)
        state = _decode(raw)
        if state is None:
            return True
        if state.latest_id != envelope.id:
            # A later dispatch than the recorded one was queued, but could not be recorded.
            return envelope.created_at > state.latest_at
        if state.pending_since is None:
            return True  # a retry of the surviving job
        # The next dispatch starts a new max_wait period.
        new = replace(state, pending_since=None)
        ttl = new.ttl(now_ts(manager.clock))
        if await manager.cache.compare_and_swap(key, raw, new.encode(), ttl):
            return True
    raise QueueError(f"Could not claim the debounced job {envelope.job_name!r}: too much traffic.")
