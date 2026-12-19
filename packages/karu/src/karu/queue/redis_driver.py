"""JSON-only Redis queue driver backed by atomic Lua scripts."""

from __future__ import annotations

import traceback
import uuid
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from karu._internal.json import decode_json, encode_json_str
from karu._internal.protocols import Clock
from karu.queue._redis_scripts import (
    ACK_SCRIPT,
    FAIL_SCRIPT,
    POP_SCRIPT,
    PUSH_SCRIPT,
    RELEASE_SCRIPT,
)
from karu.queue.contracts import JobEnvelope, escape_redis_glob, now_ts

__all__ = ["RedisDriver"]


def _decode_text(raw: bytes | str) -> str:
    return raw.decode("utf-8") if isinstance(raw, bytes) else raw


def _format_exc(exc: BaseException) -> str:
    return "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))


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

    @staticmethod
    def _make_receipt(queue: str, job_id: str, token: str) -> str:
        return f"{queue}:{job_id}:{token}"

    @staticmethod
    def _split_receipt(receipt_id: str) -> tuple[str, str, str]:
        head, sep2, token = receipt_id.rpartition(":")
        queue, sep1, job_id = head.rpartition(":")
        if not sep1 or not sep2 or not token:
            raise ValueError(f"Invalid Redis receipt_id: {receipt_id!r}.")
        return queue, job_id, token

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
        return self._make_receipt(stored.queue, job_id, "")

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
            job_id = _decode_text(res[0])
            raw_payload = _decode_text(res[1])
            attempts = int(_decode_text(res[2]))
            env = replace(JobEnvelope.from_json(raw_payload), attempts=attempts)
            return self._make_receipt(qname, job_id, owner_token), env
        return None

    async def ack(self, receipt_id: str) -> None:
        queue, job_id, token = self._split_receipt(receipt_id)
        await self._client.eval(
            ACK_SCRIPT,
            4,
            self._reserved_k(queue),
            self._owners_k(queue),
            self._attempts_k(),
            self._payload_k(job_id),
            job_id,
            token,
        )

    async def release(self, receipt_id: str, envelope: JobEnvelope, delay: float = 0.0) -> None:
        queue, job_id, token = self._split_receipt(receipt_id)
        now = now_ts(self._clock)
        available_at = now + max(0.0, float(delay))
        updated = replace(envelope, available_at=available_at)
        await self._client.eval(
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

    async def size(self, queue: str = "default") -> int:
        ready = int(await self._client.llen(self._ready_k(queue)))
        delayed = int(await self._client.zcard(self._delayed_k(queue)))
        return ready + delayed

    async def clear(self, queue: str = "default") -> int:
        ready_k = self._ready_k(queue)
        delayed_k = self._delayed_k(queue)
        reserved_k = self._reserved_k(queue)
        owners_k = self._owners_k(queue)
        ready_ids = [_decode_text(x) for x in await self._client.lrange(ready_k, 0, -1)]
        delayed_ids = [_decode_text(x) for x in await self._client.zrange(delayed_k, 0, -1)]
        reserved_ids = [_decode_text(x) for x in await self._client.zrange(reserved_k, 0, -1)]
        unique_ids = set(ready_ids) | set(delayed_ids) | set(reserved_ids)
        keys_to_delete: list[str] = [ready_k, delayed_k, reserved_k, owners_k]
        keys_to_delete.extend(self._payload_k(jid) for jid in unique_ids)
        for i in range(0, len(keys_to_delete), 200):
            await self._client.delete(*keys_to_delete[i : i + 200])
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
        queue, job_id, token = self._split_receipt(receipt_id)
        fail_uuid = uuid.uuid4().hex
        record = {
            "uuid": fail_uuid,
            "connection": connection,
            "queue": envelope.queue,
            "payload": envelope.to_json(),
            "exception": _format_exc(exc),
            "failed_at": now_ts(self._clock),
        }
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
            fail_uuid,
            encode_json_str(record),
        )
        return fail_uuid if int(moved or 0) == 1 else ""

    async def failed_jobs(self) -> list[dict[str, Any]]:
        raw_map: dict[Any, Any] = await self._client.hgetall(self._failed_k())
        records: list[dict[str, Any]] = []
        for raw_val in raw_map.values():
            decoded = decode_json(_decode_text(raw_val))
            if isinstance(decoded, dict):
                records.append(decoded)
        records.sort(key=lambda r: float(r.get("failed_at", 0.0)))
        return records

    async def find_failed(self, fail_uuid: str) -> dict[str, Any] | None:
        raw_val = await self._client.hget(self._failed_k(), fail_uuid)
        if raw_val is None:
            return None
        decoded = decode_json(_decode_text(raw_val))
        return decoded if isinstance(decoded, dict) else None

    async def forget_failed(self, fail_uuid: str) -> bool:
        return bool(int(await self._client.hdel(self._failed_k(), fail_uuid)))

    async def flush_failed(self) -> int:
        fkey = self._failed_k()
        count = int(await self._client.hlen(fkey))
        if count > 0:
            await self._client.delete(fkey)
        return count
