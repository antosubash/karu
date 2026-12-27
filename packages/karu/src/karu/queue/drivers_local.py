"""Local queue drivers: SyncDriver, DiscardDriver, and MemoryDriver."""

from __future__ import annotations

import uuid
from collections import Counter, deque
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

from karu._internal.protocols import Clock
from karu.queue.contracts import JobEnvelope, QueueCounts, failed_record, make_receipt, now_ts

__all__ = ["DiscardDriver", "MemoryDriver", "SyncDriver"]


class DiscardDriver:
    """No-op queue driver that drops all pushed jobs silently."""

    async def push(self, envelope: JobEnvelope) -> str:
        return envelope.id

    async def pop(self, queues: Sequence[str]) -> tuple[str, JobEnvelope] | None:
        return None

    async def ack(self, receipt_id: str) -> bool:
        return True

    async def release(self, receipt_id: str, envelope: JobEnvelope, delay: float = 0.0) -> bool:
        return True

    async def size(self, queue: str = "default") -> int:
        return 0

    async def counts(self) -> dict[str, QueueCounts]:
        return {}

    async def clear(self, queue: str = "default") -> int:
        return 0


class SyncDriver(DiscardDriver):
    """Execute pushed jobs inline inside an isolated UnitScope (honoring manager hooks)."""

    runs_inline: bool = True

    def __init__(self, manager: Any) -> None:
        self._manager = manager

    async def push(self, envelope: JobEnvelope) -> str:
        from karu.queue.worker import execute_envelope

        updated = replace(envelope, attempts=envelope.attempts + 1)
        await execute_envelope(
            self._manager,
            updated,
            driver=self,
            receipt_id=updated.id,
            connection=self._manager.connection_of(self),
            rethrow=True,
        )
        return updated.id


@dataclass(slots=True)
class _MemItem:
    job_id: str
    envelope: JobEnvelope
    reserved_at: float | None = None


class MemoryDriver:
    """In-memory queue driver with delayed jobs, reservations, retries, and failed store."""

    def __init__(self, *, retry_after: float = 90.0, clock: Clock | None = None) -> None:
        self._retry_after = float(retry_after)
        self._clock = clock
        self._queues: dict[str, deque[_MemItem]] = {}
        self._reserved: dict[str, _MemItem] = {}
        self._failed: dict[str, dict[str, Any]] = {}

    @property
    def retry_after(self) -> float:
        """Seconds until a reservation that isn't renewed lapses."""
        return self._retry_after

    async def push(self, envelope: JobEnvelope) -> str:
        job_id = envelope.id or uuid.uuid4().hex
        if envelope.available_at <= 0:
            envelope = replace(envelope, available_at=now_ts(self._clock))
        item = _MemItem(job_id=job_id, envelope=envelope)
        self._queues.setdefault(envelope.queue, deque()).append(item)
        return job_id

    async def bulk(self, envelopes: Sequence[JobEnvelope]) -> list[str]:
        return [await self.push(env) for env in envelopes]

    def _lapsed(self, queues: Sequence[str]) -> list[str]:
        stale = now_ts(self._clock) - self._retry_after
        return [
            rid
            for rid, item in self._reserved.items()
            if item.envelope.queue in queues
            and item.reserved_at is not None
            and item.reserved_at <= stale
        ]

    def _reclaim_expired(self, queues: Sequence[str]) -> None:
        for rid in self._lapsed(queues):
            item = self._reserved.pop(rid)
            lapsed_at = (item.reserved_at or 0) + self._retry_after
            item.envelope = replace(item.envelope, available_at=lapsed_at)
            item.reserved_at = None
            self._queues.setdefault(item.envelope.queue, deque()).appendleft(item)

    async def pop(self, queues: Sequence[str]) -> tuple[str, JobEnvelope] | None:
        now = now_ts(self._clock)
        self._reclaim_expired(queues)
        for qname in queues:
            q = self._queues.get(qname)
            if not q:
                continue
            for idx, item in enumerate(q):
                if item.envelope.available_at <= now:
                    del q[idx]
                    updated = replace(item.envelope, attempts=item.envelope.attempts + 1)
                    item.envelope = updated
                    item.reserved_at = now
                    receipt_id = make_receipt(item.job_id, updated.attempts)
                    self._reserved[receipt_id] = item
                    return receipt_id, updated
        return None

    async def renew(self, receipt_id: str) -> bool:
        item = self._reserved.get(receipt_id)
        if item is None:
            return False
        item.reserved_at = now_ts(self._clock)
        return True

    async def ack(self, receipt_id: str) -> bool:
        return self._reserved.pop(receipt_id, None) is not None

    async def release(self, receipt_id: str, envelope: JobEnvelope, delay: float = 0.0) -> bool:
        item = self._reserved.pop(receipt_id, None)
        if item is None:
            return False
        now = now_ts(self._clock)
        updated = replace(envelope, available_at=now + max(0.0, float(delay)))
        self._queues.setdefault(updated.queue, deque()).append(
            _MemItem(job_id=item.job_id, envelope=updated)
        )
        return True

    async def size(self, queue: str = "default") -> int:
        return len(self._queues.get(queue, ()))

    async def waiting_since(self) -> dict[str, float]:
        """Return since when each queue has a job that a worker could take. See ``Sizer``."""
        now = now_ts(self._clock)
        times = [
            (item.envelope.queue, item.envelope.available_at)
            for items in self._queues.values()
            for item in items
        ]
        times += [
            (item.envelope.queue, item.reserved_at + self._retry_after)
            for item in self._reserved.values()
            if item.reserved_at is not None
        ]
        waiting: dict[str, float] = {}
        for queue, since in times:
            if since <= now:
                waiting[queue] = min(since, waiting.get(queue, since))
        return waiting

    async def counts(self) -> dict[str, QueueCounts]:
        """Return how many jobs each queue has. See ``Sizer``."""
        now = now_ts(self._clock)
        lapsed = set(self._lapsed([item.envelope.queue for item in self._reserved.values()]))
        found: dict[str, Counter[str]] = {}
        for queue, items in self._queues.items():
            for item in items:
                kind = "waiting" if item.envelope.available_at <= now else "delayed"
                found.setdefault(queue, Counter())[kind] += 1
        for rid, item in self._reserved.items():
            kind = "waiting" if rid in lapsed else "running"
            found.setdefault(item.envelope.queue, Counter())[kind] += 1
        return {queue: QueueCounts(**kinds) for queue, kinds in found.items()}

    async def failed_count(self) -> int:
        return len(self._failed)

    async def clear(self, queue: str = "default") -> int:
        q = self._queues.pop(queue, None)
        removed = len(q) if q is not None else 0
        for rid in self._lapsed([queue]):
            del self._reserved[rid]
            removed += 1
        return removed

    async def fail(
        self,
        receipt_id: str,
        envelope: JobEnvelope,
        exc: BaseException,
        *,
        connection: str = "memory",
    ) -> str:
        if self._reserved.pop(receipt_id, None) is None:
            return ""
        record = failed_record(envelope, exc, connection=connection, failed_at=now_ts(self._clock))
        self._failed[record["uuid"]] = record
        return str(record["uuid"])

    async def failed_jobs(self) -> list[dict[str, Any]]:
        return list(self._failed.values())

    async def find_failed(self, fail_uuid: str) -> dict[str, Any] | None:
        row = self._failed.get(fail_uuid)
        return dict(row) if row is not None else None

    async def forget_failed(self, fail_uuid: str) -> bool:
        return self._failed.pop(fail_uuid, None) is not None

    async def flush_failed(self) -> int:
        count = len(self._failed)
        self._failed.clear()
        return count
