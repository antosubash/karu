"""JSON-only Redis cache and session stores with atomic Lua scripts."""

from __future__ import annotations

import math
from typing import Any

from karu._internal.json import decode_json, encode_json
from karu._internal.protocols import Clock
from karu._internal.strings import decode_redis_text, escape_redis_glob
from karu.cache.store import (
    BaseEnvelopeStore,
    Envelope,
    decode_envelope,
    encode_envelope,
    make_envelope,
    resolve_ttl_expiry,
)
from karu.redis._scripts import (
    ADD_SCRIPT,
    CAS_SCRIPT,
    INCR_SCRIPT,
    INCR_WINDOW_SCRIPT,
    RELEASE_LOCK_SCRIPT,
    SESSION_INVALIDATE_SCRIPT,
    SESSION_WRITE_SCRIPT,
    TOUCH_SCRIPT,
)
from karu.session.session import user_index_key

__all__ = ["RedisCacheStore", "RedisSessionStore"]


def _ttl_ms(ttl: float | None) -> int:
    if ttl is None:
        return 0
    return max(1, math.ceil(float(ttl) * 1000.0))


def _parse_number(raw: bytes | str) -> int | float:
    text = decode_redis_text(raw)
    try:
        return int(text)
    except ValueError:
        return float(text)


class RedisCacheStore(BaseEnvelopeStore):
    """JSON-only Redis cache store with prefix-scoped flush and atomic Lua ops."""

    def __init__(
        self,
        client: Any,
        *,
        prefix: str = "karu_cache:",
        clock: Clock | None = None,
    ) -> None:
        self._client = client
        self._prefix = prefix
        self._clock = clock

    def _k(self, key: str) -> str:
        return f"{self._prefix}v:{key}"

    def _lock_k(self, name: str) -> str:
        return f"{self._prefix}l:{name}"

    async def get_envelope(self, key: str) -> Envelope | None:
        raw = await self._client.get(self._k(key))
        if raw is None:
            return None
        env = decode_envelope(raw)
        if env.is_expired(self._now()):
            await self.forget(key)
            return None
        return env

    async def put_envelope(self, key: str, envelope: Envelope, ttl: float | None = None) -> bool:
        now = self._now()
        if ttl is not None and envelope.expires_at is None and envelope.stale_at is None:
            envelope = Envelope(value=envelope.value, expires_at=resolve_ttl_expiry(ttl, now))
        if ttl is not None and ttl <= 0:
            await self.forget(key)
            return True
        payload = encode_envelope(envelope)
        hard = envelope.hard_expiry()
        px = _ttl_ms(ttl) if ttl is not None else (_ttl_ms(hard - now) if hard is not None else 0)
        if px > 0:
            await self._client.set(self._k(key), payload, px=px)
        else:
            await self._client.set(self._k(key), payload)
        return True

    async def add(self, key: str, value: Any, ttl: float | None = None) -> bool:
        now = self._now()
        if ttl is not None and ttl <= 0:
            return await self.get_envelope(key) is None
        payload = encode_envelope(make_envelope(value, ttl, now))
        px = _ttl_ms(ttl)
        res = await self._client.eval(ADD_SCRIPT, 1, self._k(key), payload, str(px), str(now))
        return bool(int(res))

    async def compare_and_swap(
        self, key: str, expected: Any, new_value: Any, ttl: float | None = None
    ) -> bool:
        now = self._now()
        expected_json = encode_json(expected)
        new_payload = encode_envelope(make_envelope(new_value, ttl, now))
        px = _ttl_ms(ttl)
        res = await self._client.eval(
            CAS_SCRIPT, 1, self._k(key), expected_json, new_payload, str(px), str(now)
        )
        return bool(int(res))

    async def touch(self, key: str, ttl: float | None) -> bool:
        now = self._now()
        if ttl is None:
            px = 0
            exp_arg = ""
        elif ttl <= 0:
            px = -1
            exp_arg = ""
        else:
            px = _ttl_ms(ttl)
            exp_arg = str(resolve_ttl_expiry(ttl, now))
        res = await self._client.eval(TOUCH_SCRIPT, 1, self._k(key), str(now), str(px), exp_arg)
        return bool(int(res))

    async def increment(self, key: str, amount: int | float = 1) -> int | float:
        try:
            raw = await self._client.eval(
                INCR_SCRIPT, 1, self._k(key), str(amount), str(self._now())
            )
        except Exception as exc:
            if "non-numeric" in str(exc):
                raise TypeError(str(exc)) from exc
            raise
        return _parse_number(raw)

    async def increment_window(self, key: str, *, ttl: float) -> tuple[int, float]:
        """Atomically bump a fixed-window counter in a single Lua round-trip."""
        res = await self._client.eval(
            INCR_WINDOW_SCRIPT, 1, self._k(key), str(self._now()), str(max(0.001, float(ttl)))
        )
        return int(res[0]), float(decode_redis_text(res[1]))

    async def forget(self, key: str) -> bool:
        return bool(int(await self._client.delete(self._k(key))))

    async def flush(self) -> int:
        deleted = 0
        batch: list[Any] = []
        pattern = f"{escape_redis_glob(self._prefix)}v:*"
        async for key in self._client.scan_iter(match=pattern, count=200):
            batch.append(key)
            if len(batch) >= 200:
                deleted += int(await self._client.delete(*batch))
                batch.clear()
        if batch:
            deleted += int(await self._client.delete(*batch))
        return deleted

    async def prune(self) -> int:
        return 0

    async def acquire_lock(self, name: str, owner: str, ttl_seconds: float) -> bool:
        px = _ttl_ms(max(0.001, float(ttl_seconds)))
        res = await self._client.set(self._lock_k(name), owner.encode("utf-8"), nx=True, px=px)
        return bool(res)

    async def release_lock(self, name: str, owner: str) -> bool:
        res = await self._client.eval(
            RELEASE_LOCK_SCRIPT, 1, self._lock_k(name), owner.encode("utf-8")
        )
        return bool(int(res))

    async def force_release_lock(self, name: str) -> None:
        await self._client.delete(self._lock_k(name))


class RedisSessionStore:
    """JSON-only Redis session store with per-user session set indexing."""

    def __init__(self, client: Any, *, prefix: str = "karu_sess:", clock: Clock | None = None):
        self._client = client
        self._prefix = prefix
        self._clock = clock

    def _k(self, session_id: str) -> str:
        return f"{self._prefix}{session_id}"

    def _user_k(self, user_id: str | int) -> str:
        return f"{self._prefix}user_sessions:{user_id}"

    async def _load(self, session_id: str) -> dict[str, Any] | None:
        raw = await self._client.get(self._k(session_id))
        try:
            payload = decode_json(raw) if raw is not None else None
        except ValueError:
            return None
        return payload if isinstance(payload, dict) else None

    async def read(self, session_id: str) -> dict[str, Any] | None:
        payload = await self._load(session_id)
        data = payload.get("d") if payload is not None else None
        return data if isinstance(data, dict) else None

    async def write(
        self,
        session_id: str,
        data: dict[str, Any],
        lifetime: float,
        *,
        existing: bool = False,
        user_id: str | int | None = None,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> bool:
        del ip_address, user_agent
        px = _ttl_ms(max(0.001, float(lifetime)))
        keys = [self._k(session_id)]
        if user_id is not None:
            keys.append(self._user_k(user_id))
        written = await self._client.eval(
            SESSION_WRITE_SCRIPT,
            len(keys),
            *keys,
            encode_json({"d": data, "u": user_index_key(user_id)}),
            str(px),
            session_id.encode("utf-8"),
            "XX" if existing else "",
        )
        return bool(int(written))

    async def destroy(self, session_id: str) -> bool:
        payload = await self._load(session_id)
        if payload is not None and payload.get("u") is not None:
            await self._client.zrem(self._user_k(payload["u"]), session_id.encode("utf-8"))
        return bool(int(await self._client.delete(self._k(session_id))))

    async def gc(self) -> int:
        return 0

    async def invalidate_user_sessions(self, user_id: str | int) -> int:
        res = await self._client.eval(
            SESSION_INVALIDATE_SCRIPT,
            1,
            self._user_k(user_id),
            self._prefix,
            str(user_id),
        )
        return int(res)
