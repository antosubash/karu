"""JSON-only Redis queue driver backed by atomic Lua scripts."""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import replace
from itertools import batched
from typing import Any

from karu._internal.json import decode_json, encode_json_str
from karu._internal.protocols import Clock
from karu._internal.strings import decode_redis_text
from karu.queue._redis_scripts import (
    ACK_SCRIPT,
    CLEAR_SCRIPT,
    FAIL_SCRIPT,
    POP_SCRIPT,
    PUSH_SCRIPT,
    RELEASE_SCRIPT,
    RENEW_SCRIPT,
    WAITING_SCRIPT,
)
from karu.queue.contracts import (
    JobEnvelope,
    QueueCounts,
    decode_reserved,
    escape_redis_glob,
    failed_record,
    make_receipt,
    now_ts,
    split_receipt,
)

__all__ = ["RedisDriver"]

# Jobs deleted per script call, so that clearing a long queue doesn't block Redis.
_PUSH_BATCH = 500
_CLEAR_BATCH = 500


class RedisDriver:
    """Async Redis queue driver with delayed zset, owner-checked reservations, and failed hash."""

    is_shared: bool = True

    def __init__(
        self,
        client: Any,
        *,
        prefix: str = "karu_q:",
        retry_after: float = 90.0,
        clock: Clock | None = None,
    ) -> None:
        self._client = client
        self._prefix = prefix
        self._retry_after = float(retry_after)
        self._clock = clock

    @property
    def client(self) -> Any:
        """The underlying async Redis client (shared with RedisBatchStore)."""
        return self._client

    @property
    def prefix(self) -> str:
        """Key prefix for every key this driver writes (``QUEUE_PREFIX``)."""
        return self._prefix

    @property
    def retry_after(self) -> float:
        """Seconds until a reservation that isn't renewed lapses."""
        return self._retry_after

    def _payload_prefix(self) -> str:
        return f"{self._prefix}payload:"

    def _payload_k(self, job_id: str) -> str:
        return f"{self._prefix}payload:{job_id}"

    def _ready_k(self, queue: str) -> str:
        return f"{self._prefix}queue:{queue}"

    def _delayed_k(self, queue: str) -> str:
        return f"{self._prefix}delayed:{queue}"

    def _reserved_k(self, queue: str) -> str:
        return f"{self._prefix}reserved:{queue}"

    def _owners_k(self, queue: str) -> str:
        return f"{self._prefix}owners:{queue}"

    def _attempts_k(self) -> str:
        return f"{self._prefix}attempts"

    def _new_settled_k(self) -> str:
        """Return a key for one ``ack()`` or ``fail()``, which only a resend of it finds set."""
        return f"{self._prefix}settled:{uuid.uuid4().hex}"

    def _queue_names_k(self) -> str:
        return f"{self._prefix}queue_names"

    def _failed_k(self) -> str:
        return f"{self._prefix}failed"

    def _failed_times_k(self) -> str:
        return f"{self._prefix}failed_times"

    async def push(self, envelope: JobEnvelope) -> str:
        receipt, args = self._push_call(envelope)
        await self._client.eval(PUSH_SCRIPT, 5, *args)
        return receipt

    async def bulk(self, envelopes: Sequence[JobEnvelope]) -> list[str]:
        receipts: list[str] = []
        for batch in batched(envelopes, _PUSH_BATCH):
            async with self._client.pipeline(transaction=False) as pipe:
                for envelope in batch:
                    receipt, args = self._push_call(envelope)
                    pipe.eval(PUSH_SCRIPT, 5, *args)
                    receipts.append(receipt)
                await pipe.execute()
        return receipts

    def _push_call(self, envelope: JobEnvelope) -> tuple[str, tuple[str, ...]]:
        """Return the receipt of a new job, and the keys and arguments of ``PUSH_SCRIPT``."""
        now = now_ts(self._clock)
        job_id = envelope.id or uuid.uuid4().hex
        available_at = envelope.available_at if envelope.available_at > 0 else now
        created_at = envelope.created_at if envelope.created_at > 0 else now
        stored = replace(envelope, id=job_id, available_at=available_at, created_at=created_at)
        args = (
            self._payload_k(job_id),
            self._ready_k(stored.queue),
            self._delayed_k(stored.queue),
            self._attempts_k(),
            self._queue_names_k(),
            job_id,
            stored.to_json(),
            str(available_at),
            str(now),
            str(stored.attempts),
            stored.queue,
        )
        return make_receipt(stored.queue, job_id, ""), args

    async def pop(self, queues: Sequence[str]) -> tuple[str, JobEnvelope] | None:
        if not queues:
            return None
        now = now_ts(self._clock)
        stale = now - self._retry_after
        payload_prefix = self._payload_prefix()
        for qname in queues:
            owner_token = uuid.uuid4().hex
            res = await self._client.eval(
                POP_SCRIPT,
                5,
                self._ready_k(qname),
                self._delayed_k(qname),
                self._reserved_k(qname),
                self._owners_k(qname),
                self._attempts_k(),
                str(now),
                str(stale),
                payload_prefix,
                owner_token,
            )
            if not res:
                continue
            job_id = decode_redis_text(res[0])
            env = decode_reserved(
                decode_redis_text(res[1]),
                job_id=job_id,
                queue=qname,
                attempts=int(decode_redis_text(res[2])),
            )
            return make_receipt(qname, job_id, owner_token), env
        return None

    async def renew(self, receipt_id: str) -> bool:
        queue, job_id, token = split_receipt(receipt_id, 3, label="Redis receipt_id")
        renewed = await self._client.eval(
            RENEW_SCRIPT,
            2,
            self._reserved_k(queue),
            self._owners_k(queue),
            job_id,
            token,
            str(now_ts(self._clock)),
        )
        return int(renewed or 0) == 1

    async def ack(self, receipt_id: str) -> bool:
        queue, job_id, token = split_receipt(receipt_id, 3, label="Redis receipt_id")
        removed = await self._client.eval(
            ACK_SCRIPT,
            5,
            self._reserved_k(queue),
            self._owners_k(queue),
            self._attempts_k(),
            self._payload_k(job_id),
            self._new_settled_k(),
            job_id,
            token,
        )
        return int(removed or 0) == 1

    async def release(self, receipt_id: str, envelope: JobEnvelope, delay: float = 0.0) -> bool:
        queue, job_id, token = split_receipt(receipt_id, 3, label="Redis receipt_id")
        now = now_ts(self._clock)
        available_at = now + max(0.0, float(delay))
        updated = replace(envelope, available_at=available_at)
        released = await self._client.eval(
            RELEASE_SCRIPT,
            6,
            self._reserved_k(queue),
            self._owners_k(queue),
            self._ready_k(queue),
            self._delayed_k(queue),
            self._payload_k(job_id),
            self._attempts_k(),
            job_id,
            token,
            updated.to_json(),
            str(available_at),
            str(now),
            str(updated.attempts),
        )
        return int(released or 0) == 1

    async def size(self, queue: str = "default") -> int:
        ready = int(await self._client.llen(self._ready_k(queue)))
        delayed = int(await self._client.zcard(self._delayed_k(queue)))
        return ready + delayed

    async def waiting_since(self) -> dict[str, float]:
        """Return since when each queue has a job that a worker could take. See ``Sizer``."""
        now = now_ts(self._clock)
        waiting: dict[str, float] = {}
        for name in await self._client.smembers(self._queue_names_k()):
            queue = decode_redis_text(name)
            ready, delayed, reserved = await self._client.eval(
                WAITING_SCRIPT,
                5,
                self._ready_k(queue),
                self._delayed_k(queue),
                self._reserved_k(queue),
                self._owners_k(queue),
                self._queue_names_k(),
                self._payload_prefix(),
                queue,
            )
            times = [float(time) for time in (ready, delayed) if time]
            if reserved:
                times.append(float(reserved) + self._retry_after)
            if times and (since := min(times)) <= now:
                waiting[queue] = since
        return waiting

    async def counts(self) -> dict[str, QueueCounts]:
        """Return how many jobs each queue has. See ``Sizer``."""
        now = now_ts(self._clock)
        stale = now - self._retry_after
        names = await self._client.smembers(self._queue_names_k())
        queues = sorted(decode_redis_text(name) for name in names)
        # In a transaction, because a job that moves between two reads would count twice or below 0.
        async with self._client.pipeline(transaction=True) as pipe:
            for queue in queues:
                pipe.llen(self._ready_k(queue))
                pipe.zcount(self._delayed_k(queue), "-inf", now)
                pipe.zcard(self._delayed_k(queue))
                pipe.zcount(self._reserved_k(queue), "-inf", stale)
                pipe.zcard(self._reserved_k(queue))
            replies = await pipe.execute()
        found = {}
        for index, queue in enumerate(queues):
            ready, due, scheduled, lapsed, reserved = replies[index * 5 : index * 5 + 5]
            counts = QueueCounts(ready + due + lapsed, scheduled - due, reserved - lapsed)
            if counts != QueueCounts():
                found[queue] = counts
        return found

    async def clear(self, queue: str = "default") -> int:
        """Delete the jobs that no worker is running; return how many there were."""
        total, seen = 0, _CLEAR_BATCH
        while seen == _CLEAR_BATCH:
            seen, deleted = await self._client.eval(
                CLEAR_SCRIPT,
                5,
                self._ready_k(queue),
                self._delayed_k(queue),
                self._reserved_k(queue),
                self._owners_k(queue),
                self._attempts_k(),
                str(now_ts(self._clock) - self._retry_after),
                self._payload_prefix(),
                str(_CLEAR_BATCH),
            )
            total += int(deleted)
        return total

    async def scan_keys(self) -> list[bytes | str]:
        """List all Redis keys under this driver's literal prefix (glob-escaped)."""
        pattern = f"{escape_redis_glob(self._prefix)}*"
        return [key async for key in self._client.scan_iter(match=pattern, count=200)]

    async def fail(
        self,
        receipt_id: str,
        envelope: JobEnvelope,
        exc: BaseException,
        *,
        connection: str = "redis",
    ) -> str:
        queue, job_id, token = split_receipt(receipt_id, 3, label="Redis receipt_id")
        record = failed_record(envelope, exc, connection=connection, failed_at=now_ts(self._clock))
        moved = await self._client.eval(
            FAIL_SCRIPT,
            7,
            self._reserved_k(queue),
            self._owners_k(queue),
            self._attempts_k(),
            self._payload_k(job_id),
            self._new_settled_k(),
            self._failed_k(),
            self._failed_times_k(),
            job_id,
            token,
            record["uuid"],
            encode_json_str(record),
            record["failed_at"],
        )
        return str(record["uuid"]) if int(moved or 0) == 1 else ""

    async def failed_jobs(self) -> list[dict[str, Any]]:
        raw_map: dict[Any, Any] = await self._client.hgetall(self._failed_k())
        records = _decode_records(raw_map.values())
        records.sort(key=_failed_at)
        return records

    async def latest_failed(self, limit: int) -> list[dict[str, Any]]:
        """Return the newest failed jobs first, reading only the ids of the older ones."""
        await self._sync_failed_times()
        records: list[dict[str, Any]] = []
        read = 0
        while missing := limit - len(records):
            keys = await self._client.zrevrange(self._failed_times_k(), read, read + missing - 1)
            if not keys:
                break
            read += len(keys)
            found = await self._client.hmget(self._failed_k(), keys)
            records += _decode_records(raw for raw in found if raw is not None)
        return records

    async def _sync_failed_times(self) -> None:
        """Repair the times after a process with an older version of Karu, which doesn't keep them.

        The times are read first, so that a job that fails meanwhile isn't taken for a deleted one.
        """
        failed, times = self._failed_k(), self._failed_times_k()
        timed = set(await self._client.zrange(times, 0, -1))
        stored = set(await self._client.hkeys(failed))
        if deleted := timed - stored:
            await self._client.zrem(times, *deleted)
        if untimed := list(stored - timed):
            found = await self._client.hmget(failed, untimed)
            known = {
                key: next((_failed_at(record) for record in _decode_records([raw])), 0.0)
                for key, raw in zip(untimed, found, strict=True)
                if raw is not None
            }
            if known:
                await self._client.zadd(times, known)

    async def failed_count(self) -> int:
        return max(0, int(await self._client.hlen(self._failed_k())))

    async def find_failed(self, fail_uuid: str) -> dict[str, Any] | None:
        raw_val = await self._client.hget(self._failed_k(), fail_uuid)
        if raw_val is None:
            return None
        decoded = decode_json(decode_redis_text(raw_val))
        return decoded if isinstance(decoded, dict) else None

    async def forget_failed(self, fail_uuid: str) -> bool:
        await self._client.zrem(self._failed_times_k(), fail_uuid)
        return bool(int(await self._client.hdel(self._failed_k(), fail_uuid)))

    async def flush_failed(self) -> int:
        fkey = self._failed_k()
        count = int(await self._client.hlen(fkey))
        if count > 0:
            await self._client.delete(fkey, self._failed_times_k())
        return count


def _decode_records(values: Iterable[Any]) -> list[dict[str, Any]]:
    decoded = (decode_json(decode_redis_text(value)) for value in values)
    return [record for record in decoded if isinstance(record, dict)]


def _failed_at(record: dict[str, Any]) -> float:
    return float(record.get("failed_at", 0.0))
