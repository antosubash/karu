"""Redis-backed RedisBatchStore: atomic Lua counters and exactly-once transition claims."""

from __future__ import annotations

import uuid
from typing import Any

from karu._internal.json import decode_json, encode_json_str
from karu._internal.protocols import Clock
from karu._internal.strings import decode_redis_text
from karu.queue.chains import Batch, BatchOutcome
from karu.queue.contracts import now_ts

__all__ = ["RedisBatchStore"]

# Shared tail: claim finished_at with HSETNX (exactly one caller), expire finished batches,
# and return [finished_now, first_failure, HGETALL, failed ids].
_FINISH_TAIL = """
local finished_now = 0
if pending == 0 and redis.call('HSETNX', KEYS[1], 'finished_at', ARGV[1]) == 1 then
  finished_now = 1
  local ttl = tonumber(ARGV[2])
  if ttl and ttl > 0 then
    redis.call('EXPIRE', KEYS[1], ttl)
    redis.call('EXPIRE', KEYS[2], ttl)
  end
end
return {finished_now, first_failure, redis.call('HGETALL', KEYS[1]),
        redis.call('LRANGE', KEYS[2], 0, -1)}
"""

# KEYS: [batch_hash, failed_list]  ARGV: [now, finished_ttl]
_SUCCESS_SCRIPT = (
    """
if redis.call('EXISTS', KEYS[1]) == 0 then return nil end
local first_failure = 0
local pending = tonumber(redis.call('HGET', KEYS[1], 'pending_jobs')) or 0
if pending > 0 then pending = redis.call('HINCRBY', KEYS[1], 'pending_jobs', -1) end
"""
    + _FINISH_TAIL
)

# KEYS: [batch_hash, failed_list]  ARGV: [now, finished_ttl, job_id]
_FAILURE_SCRIPT = (
    """
if redis.call('EXISTS', KEYS[1]) == 0 then return nil end
local failed = redis.call('HINCRBY', KEYS[1], 'failed_jobs', 1)
local first_failure = 0
if failed == 1 then first_failure = 1 end
redis.call('RPUSH', KEYS[2], ARGV[3])
if redis.call('HGET', KEYS[1], 'allow_failures') ~= '1' then
  redis.call('HSETNX', KEYS[1], 'cancelled_at', ARGV[1])
end
local pending = tonumber(redis.call('HGET', KEYS[1], 'pending_jobs')) or 0
if pending > 0 then pending = redis.call('HINCRBY', KEYS[1], 'pending_jobs', -1) end
"""
    + _FINISH_TAIL
)

# KEYS: [batch_hash]  ARGV: [now]
_CANCEL_SCRIPT = """
if redis.call('EXISTS', KEYS[1]) == 0 then return 0 end
redis.call('HSETNX', KEYS[1], 'cancelled_at', ARGV[1])
return 1
"""


class RedisBatchStore:
    """BatchRepository on Redis hashes, safe across processes sharing one Redis.

    Counters change only inside Lua scripts; ``finished_at`` / ``cancelled_at`` are
    claimed with ``HSETNX`` so the finishing transition is observed by exactly one worker.
    Finished batches expire after ``finished_ttl`` seconds (``0`` keeps them forever).
    """

    is_shared: bool = True

    def __init__(
        self,
        client: Any,
        *,
        prefix: str = "karu_q:",
        clock: Clock | None = None,
        finished_ttl: int = 7 * 86400,
    ) -> None:
        self._client = client
        self._prefix = prefix
        self._clock = clock
        self._ttl = max(0, int(finished_ttl))

    def _hash_k(self, batch_id: str) -> str:
        return f"{self._prefix}batch:{batch_id}"

    def _failed_k(self, batch_id: str) -> str:
        return f"{self._prefix}batch:{batch_id}:failed"

    @staticmethod
    def _decode(batch_id: str, raw_hash: Any, raw_failed: Any) -> Batch:
        if isinstance(raw_hash, dict):
            items = list(raw_hash.items())
        else:
            flat = list(raw_hash or [])
            items = list(zip(flat[0::2], flat[1::2], strict=True))
        data = {decode_redis_text(k): decode_redis_text(v) for k, v in items}
        opts = decode_json(data.get("options", "{}"))

        def _opt_float(key: str) -> float | None:
            value = data.get(key)
            return None if value in (None, "") else float(value)

        return Batch(
            id=batch_id,
            name=data.get("name", ""),
            total_jobs=int(data.get("total_jobs", 0)),
            pending_jobs=int(data.get("pending_jobs", 0)),
            failed_jobs=int(data.get("failed_jobs", 0)),
            failed_job_ids=tuple(decode_redis_text(x) for x in (raw_failed or [])),
            options=dict(opts) if isinstance(opts, dict) else {},
            cancelled_at=_opt_float("cancelled_at"),
            created_at=float(data.get("created_at", 0.0)),
            finished_at=_opt_float("finished_at"),
        )

    async def create(
        self,
        *,
        name: str,
        total_jobs: int,
        options: dict[str, Any] | None = None,
        batch_id: str | None = None,
    ) -> Batch:
        now = now_ts(self._clock)
        bid = batch_id or uuid.uuid4().hex
        opts = dict(options or {})
        mapping: dict[str, str] = {
            "name": name,
            "total_jobs": str(total_jobs),
            "pending_jobs": str(total_jobs),
            "failed_jobs": "0",
            "allow_failures": "1" if opts.get("allow_failures") else "0",
            "options": encode_json_str(opts),
            "created_at": repr(now),
        }
        if total_jobs == 0:
            mapping["finished_at"] = repr(now)
        await self._client.hset(self._hash_k(bid), mapping=mapping)
        if total_jobs == 0 and self._ttl:
            await self._client.expire(self._hash_k(bid), self._ttl)
        return Batch(
            id=bid,
            name=name,
            total_jobs=total_jobs,
            pending_jobs=total_jobs,
            failed_jobs=0,
            options=opts,
            created_at=now,
            finished_at=now if total_jobs == 0 else None,
        )

    async def find(self, batch_id: str) -> Batch | None:
        raw = await self._client.hgetall(self._hash_k(batch_id))
        if not raw:
            return None
        failed = await self._client.lrange(self._failed_k(batch_id), 0, -1)
        return self._decode(batch_id, raw, failed)

    def _outcome(self, batch_id: str, res: Any) -> BatchOutcome | None:
        if not res:
            return None
        batch = self._decode(batch_id, res[2], res[3])
        return BatchOutcome(batch, first_failure=int(res[1]) == 1, finished_now=int(res[0]) == 1)

    async def record_success(self, batch_id: str) -> BatchOutcome | None:
        res = await self._client.eval(
            _SUCCESS_SCRIPT,
            2,
            self._hash_k(batch_id),
            self._failed_k(batch_id),
            repr(now_ts(self._clock)),
            str(self._ttl),
        )
        return self._outcome(batch_id, res)

    async def record_failure(self, batch_id: str, job_id: str) -> BatchOutcome | None:
        res = await self._client.eval(
            _FAILURE_SCRIPT,
            2,
            self._hash_k(batch_id),
            self._failed_k(batch_id),
            repr(now_ts(self._clock)),
            str(self._ttl),
            job_id,
        )
        return self._outcome(batch_id, res)

    async def cancel(self, batch_id: str) -> Batch | None:
        await self._client.eval(
            _CANCEL_SCRIPT, 1, self._hash_k(batch_id), repr(now_ts(self._clock))
        )
        return await self.find(batch_id)

    async def delete(self, batch_id: str) -> bool:
        deleted = await self._client.delete(self._hash_k(batch_id), self._failed_k(batch_id))
        return int(deleted) > 0
