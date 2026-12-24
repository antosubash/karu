"""JSON-only Redis queue driver backed by atomic Lua scripts."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from karu._internal.json import decode_json, encode_json_str
from karu._internal.protocols import Clock
from karu._internal.strings import decode_redis_text
from karu.queue._redis_scripts import (
    ACK_SCRIPT,
    FAIL_SCRIPT,
    POP_SCRIPT,
    PUSH_SCRIPT,
    RELEASE_SCRIPT,
    RENEW_SCRIPT,
)
from karu.queue.contracts import (
    JobEnvelope,
    decode_reserved,
    escape_redis_glob,
    failed_record,
    make_receipt,
    now_ts,
    split_receipt,
)

__all__ = ["RedisDriver"]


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

    def _failed_k(self) -> str:
        return f"{self._prefix}failed"

    async def push(self, envelope: JobEnvelope) -> str:
        now = now_ts(self._clock)
        job_id = envelope.id or uuid.uuid4().hex
        available_at = envelope.available_at if envelope.available_at > 0 else now
        created_at = envelope.created_at if envelope.created_at > 0 else now
        stored = replace(envelope, id=job_id, available_at=available_at, created_at=created_at)
        await self._client.eval(
            PUSH_SCRIPT,
            4,
            self._payload_k(job_id),
            self._ready_k(stored.queue),
            self._delayed_k(stored.queue),
            self._attempts_k(),
            job_id,
            stored.to_json(),
            str(available_at),
            str(now),
            str(stored.attempts),
        )
        return make_receipt(stored.queue, job_id, "")

    async def bulk(self, envelopes: Sequence[JobEnvelope]) -> list[str]:
        return [await self.push(env) for env in envelopes]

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
            4,
            self._reserved_k(queue),
            self._owners_k(queue),
            self._attempts_k(),
            self._payload_k(job_id),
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

    async def clear(self, queue: str = "default") -> int:
        ready_k = self._ready_k(queue)
        delayed_k = self._delayed_k(queue)
        reserved_k = self._reserved_k(queue)
        owners_k = self._owners_k(queue)
        ready_ids = [decode_redis_text(x) for x in await self._client.lrange(ready_k, 0, -1)]
        delayed_ids = [decode_redis_text(x) for x in await self._client.zrange(delayed_k, 0, -1)]
        stale = now_ts(self._clock) - self._retry_after
        lapsed = await self._client.zrangebyscore(reserved_k, "-inf", stale)
        lapsed_ids = [decode_redis_text(x) for x in lapsed]
        unique_ids = set(ready_ids) | set(delayed_ids) | set(lapsed_ids)
        keys_to_delete: list[str] = [ready_k, delayed_k]
        keys_to_delete.extend(self._payload_k(jid) for jid in unique_ids)
        for i in range(0, len(keys_to_delete), 200):
            await self._client.delete(*keys_to_delete[i : i + 200])
        if lapsed_ids:
            await self._client.zrem(reserved_k, *lapsed_ids)
            await self._client.hdel(owners_k, *lapsed_ids)
        if unique_ids:
            await self._client.hdel(self._attempts_k(), *unique_ids)
        return len(unique_ids)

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
            5,
            self._reserved_k(queue),
            self._owners_k(queue),
            self._attempts_k(),
            self._payload_k(job_id),
            self._failed_k(),
            job_id,
            token,
            record["uuid"],
            encode_json_str(record),
        )
        return str(record["uuid"]) if int(moved or 0) == 1 else ""

    async def failed_jobs(self) -> list[dict[str, Any]]:
        raw_map: dict[Any, Any] = await self._client.hgetall(self._failed_k())
        records: list[dict[str, Any]] = []
        for raw_val in raw_map.values():
            decoded = decode_json(decode_redis_text(raw_val))
            if isinstance(decoded, dict):
                records.append(decoded)
        records.sort(key=lambda r: float(r.get("failed_at", 0.0)))
        return records

    async def failed_count(self) -> int:
        return max(0, int(await self._client.hlen(self._failed_k())))

    async def find_failed(self, fail_uuid: str) -> dict[str, Any] | None:
        raw_val = await self._client.hget(self._failed_k(), fail_uuid)
        if raw_val is None:
            return None
        decoded = decode_json(decode_redis_text(raw_val))
        return decoded if isinstance(decoded, dict) else None

    async def forget_failed(self, fail_uuid: str) -> bool:
        return bool(int(await self._client.hdel(self._failed_k(), fail_uuid)))

    async def flush_failed(self) -> int:
        fkey = self._failed_k()
        count = int(await self._client.hlen(fkey))
        if count > 0:
            await self._client.delete(fkey)
        return count
