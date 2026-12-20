"""Local queue drivers: SyncDriver, DiscardDriver, and MemoryDriver."""

from __future__ import annotations

import traceback
import uuid
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

from karu._internal.protocols import Clock
from karu.queue.contracts import JobEnvelope, now_ts

__all__ = ["DiscardDriver", "MemoryDriver", "SyncDriver"]


class SyncDriver:
    """Execute pushed jobs inline inside an isolated UnitScope (honoring manager hooks)."""

    supports_retry: bool = False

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
            connection="sync",
            rethrow=True,
        )
        return updated.id

    async def pop(self, queues: Sequence[str]) -> tuple[str, JobEnvelope] | None:
        return None

    async def ack(self, receipt_id: str) -> None:
        return None

    async def release(self, receipt_id: str, envelope: JobEnvelope, delay: float = 0.0) -> None:
        return None

    async def size(self, queue: str = "default") -> int:
        return 0

    async def clear(self, queue: str = "default") -> int:
        return 0


class DiscardDriver:
    """No-op queue driver that drops all pushed jobs silently."""

    async def push(self, envelope: JobEnvelope) -> str:
        return envelope.id

    async def pop(self, queues: Sequence[str]) -> tuple[str, JobEnvelope] | None:
        return None

    async def ack(self, receipt_id: str) -> None:
        return None

    async def release(self, receipt_id: str, envelope: JobEnvelope, delay: float = 0.0) -> None:
        return None

    async def size(self, queue: str = "default") -> int:
        return 0

    async def clear(self, queue: str = "default") -> int:
        return 0


@dataclass(slots=True)
class _MemItem:
    receipt_id: str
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

    async def push(self, envelope: JobEnvelope) -> str:
        receipt_id = envelope.id or uuid.uuid4().hex
        item = _MemItem(receipt_id=receipt_id, envelope=envelope)
        self._queues.setdefault(envelope.queue, deque()).append(item)
        return receipt_id

    async def bulk(self, envelopes: Sequence[JobEnvelope]) -> list[str]:
        return [await self.push(env) for env in envelopes]

    def _reclaim_expired(self, queue_set: set[str], now: float) -> None:
        stale = now - self._retry_after
        to_reclaim = [
            rid
            for rid, item in self._reserved.items()
            if item.envelope.queue in queue_set
            and item.reserved_at is not None
            and item.reserved_at <= stale
        ]
        for rid in to_reclaim:
            item = self._reserved.pop(rid)
            item.reserved_at = None
            self._queues.setdefault(item.envelope.queue, deque()).appendleft(item)

    async def pop(self, queues: Sequence[str]) -> tuple[str, JobEnvelope] | None:
        now = now_ts(self._clock)
        self._reclaim_expired(set(queues), now)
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
                    self._reserved[item.receipt_id] = item
                    return item.receipt_id, updated
        return None

    async def ack(self, receipt_id: str) -> None:
        self._reserved.pop(receipt_id, None)

    async def release(self, receipt_id: str, envelope: JobEnvelope, delay: float = 0.0) -> None:
        self._reserved.pop(receipt_id, None)
        now = now_ts(self._clock)
        updated = replace(envelope, available_at=now + max(0.0, float(delay)))
        self._queues.setdefault(updated.queue, deque()).append(
            _MemItem(receipt_id=receipt_id, envelope=updated)
        )

    async def size(self, queue: str = "default") -> int:
        return len(self._queues.get(queue, ()))

    async def failed_count(self) -> int:
        return len(self._failed)

    async def clear(self, queue: str = "default") -> int:
        q = self._queues.pop(queue, None)
        removed = len(q) if q is not None else 0
        reserved_keys = [rid for rid, it in self._reserved.items() if it.envelope.queue == queue]
        for rid in reserved_keys:
            self._reserved.pop(rid, None)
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
        self._reserved.pop(receipt_id, None)
        fail_uuid = uuid.uuid4().hex
        formatted = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        self._failed[fail_uuid] = {
            "uuid": fail_uuid,
            "connection": connection,
            "queue": envelope.queue,
            "payload": envelope.to_json(),
            "exception": formatted,
            "failed_at": now_ts(self._clock),
        }
        return fail_uuid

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
