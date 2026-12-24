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
    EnvelopeChange,
    encode_envelope,
    live_envelope,
    make_envelope,
)
from karu.redis._scripts import (
    INCR_SCRIPT,
    INCR_WINDOW_SCRIPT,
    RELEASE_LOCK_SCRIPT,
    SESSION_INVALIDATE_SCRIPT,
    SESSION_WRITE_SCRIPT,
    SWAP_SCRIPT,
    TOUCH_SCRIPT,
)

__all__ = ["RedisCacheStore", "RedisSessionStore"]


def _ttl_ms(ttl: float) -> int:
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
        return live_envelope(await self._client.get(self._k(key)), self._now())

    async def many(self, keys: list[str] | tuple[str, ...]) -> dict[str, Any]:
        if not keys:
            return {}
        now = self._now()
        raws = await self._client.mget([self._k(key) for key in keys])
        envelopes = zip(keys, (live_envelope(raw, now) for raw in raws), strict=True)
        return {key: None if env is None else env.value for key, env in envelopes}

    def _expiry_ms(self, envelope: Envelope) -> int:
        """Milliseconds until Redis may drop the entry, or 0 to keep it."""
        expiry = envelope.hard_expiry()
        return 0 if expiry is None else _ttl_ms(expiry - self._now())

    async def put_envelope(self, key: str, envelope: Envelope) -> bool:
        name, payload, px = self._entry(key, envelope)
        await self._client.set(name, payload, px=px)
        return True

    def _entry(self, key: str, envelope: Envelope) -> tuple[str, bytes, int | None]:
        """Return the Redis key, text and lifetime in milliseconds for an entry."""
        return self._k(key), encode_envelope(envelope), self._expiry_ms(envelope) or None

    async def put_many(self, values: dict[str, Any], ttl: float | None = None) -> bool:
        if values:
            now = self._now()
            async with self._client.pipeline(transaction=False) as pipe:
                for key, value in values.items():
                    name, payload, px = self._entry(key, make_envelope(value, ttl, now))
                    pipe.set(name, payload, px=px)
                await pipe.execute()
        return True

    async def add(self, key: str, value: Any, ttl: float | None = None) -> bool:
        # One round trip when the key is free, else look whether the entry is still live.
        name, payload, px = self._entry(key, make_envelope(value, ttl, self._now()))
        if await self._client.set(name, payload, px=px, nx=True):
            return True
        return await super().add(key, value, ttl)

    async def touch(self, key: str, ttl: float | None) -> bool:
        now = self._now()
        new = make_envelope(None, ttl, now)
        touched = await self._client.eval(
            TOUCH_SCRIPT,
            1,
            self._k(key),
            str(now),
            encode_json(new.expires_at),
            str(self._expiry_ms(new)),
        )
        return await super().touch(key, ttl) if int(touched) < 0 else bool(int(touched))

    async def update_envelope(self, key: str, change: EnvelopeChange) -> bool:
        while True:  # each failed swap means that another writer succeeded
            raw = await self._client.get(self._k(key))
            current = live_envelope(raw, self._now())
            new = change(current)
            if new is current:
                return False
            swapped = await self._client.eval(
                SWAP_SCRIPT,
                1,
                self._k(key),
                b"" if raw is None else raw,
                b"" if new is None else encode_envelope(new),
                "0" if new is None else str(self._expiry_ms(new)),
            )
            if int(swapped):
                return True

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
        px = _ttl_ms(ttl_seconds)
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
        return f"{self._prefix}user:{user_id}"

    async def read(self, session_id: str) -> dict[str, Any] | None:
        raw = await self._client.get(self._k(session_id))
        if raw is None:
            return None
        payload = decode_json(raw)
        if not isinstance(payload, dict) or not isinstance(payload.get("d"), dict):
            return None
        return dict(payload["d"])

    async def write(
        self,
        session_id: str,
        data: dict[str, Any],
        lifetime: float,
        *,
        user_id: str | int | None = None,
    ) -> None:
        px = _ttl_ms(max(0.001, float(lifetime)))
        encoded = encode_json({"d": data, "u": user_id})
        if user_id is not None:
            await self._client.eval(
                SESSION_WRITE_SCRIPT,
                2,
                self._k(session_id),
                self._user_k(user_id),
                encoded,
                str(px),
                session_id.encode("utf-8"),
            )
        else:
            await self._client.eval(
                SESSION_WRITE_SCRIPT,
                1,
                self._k(session_id),
                encoded,
                str(px),
            )

    async def destroy(self, session_id: str) -> bool:
        skey = self._k(session_id)
        raw = await self._client.get(skey)
        if raw is not None:
            try:
                payload = decode_json(raw)
            except ValueError:
                payload = None
            if isinstance(payload, dict) and payload.get("u") is not None:
                await self._client.srem(self._user_k(payload["u"]), session_id.encode("utf-8"))
        return bool(int(await self._client.delete(skey)))

    async def gc(self) -> int:
        return 0

    async def invalidate_user_sessions(self, user_id: str | int) -> int:
        res = await self._client.eval(
            SESSION_INVALIDATE_SCRIPT,
            1,
            self._user_k(user_id),
            self._prefix,
        )
        return int(res)
