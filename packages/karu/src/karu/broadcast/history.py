"""Bounded per-channel broadcast history with sequence numbers (``BROADCAST_HISTORY``).

``LocalHistory`` keeps a per-process deque per channel (``local`` driver). ``RedisHistory``
assigns sequence numbers with one Lua script per publish — ``INCR`` the channel counter,
``XADD`` the message to a capped stream with id ``<seq>-0`` and ``PUBLISH`` it — so Redis'
single-threaded execution makes the per-channel order gap-free across every node.

A new counter starts at the current time in milliseconds, not at 1. After a restart or an
expiry it therefore continues above every number a client may still hold, and that client is
told ``resume_failed`` instead of being replayed frames from a different sequence.
"""

from __future__ import annotations

from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from karu import dates as karu_date
from karu._internal.json import decode_json
from karu._internal.strings import decode_redis_text
from karu.reverb import HistoryWindow, window_from

__all__ = ["PUBLISH_LUA", "LocalHistory", "RedisHistory", "split_sequenced"]

# KEYS: seq_1, hist_1, seq_2, hist_2, ...  ARGV: pubsub channel, payload, maxlen, ttl_ms.
PUBLISH_LUA = """
local seqs = {}
for i = 1, #KEYS, 2 do
  local seq = redis.call('INCR', KEYS[i])
  if seq == 1 then
    local now = redis.call('TIME')
    seq = redis.call('INCRBY', KEYS[i], now[1] * 1000 + math.floor(now[2] / 1000))
    redis.call('DEL', KEYS[i + 1])
  end
  redis.call('XADD', KEYS[i + 1], 'MAXLEN', ARGV[3], seq .. '-0', 'm', ARGV[2])
  if tonumber(ARGV[4]) > 0 then
    redis.call('PEXPIRE', KEYS[i], ARGV[4])
    redis.call('PEXPIRE', KEYS[i + 1], ARGV[4])
  end
  seqs[#seqs + 1] = seq
end
redis.call('PUBLISH', ARGV[1], 'S' .. table.concat(seqs, ',') .. '|' .. ARGV[2])
return seqs
"""


def split_sequenced(raw: Any) -> tuple[list[int], str]:
    """Split a pub/sub payload into its ``S1,2|{json}`` sequence prefix and JSON body."""
    text = decode_redis_text(raw)
    if not text.startswith("S"):
        return [], text
    head, _, body = text.partition("|")
    return [int(part) for part in head[1:].split(",") if part], body


@dataclass(slots=True)
class _LocalChannel:
    seq: int
    published_at: float
    frames: deque[tuple[int, str, Any]]


class LocalHistory:
    """Per-process ring buffer of the last ``size`` frames of each channel.

    A channel is forgotten ``ttl`` seconds after its last publish (0 keeps it forever).
    """

    def __init__(self, size: int, *, ttl: float = 86400.0) -> None:
        if int(size) < 1:
            raise ValueError("LocalHistory size must be >= 1.")
        self.size = int(size)
        self.ttl = float(ttl)
        self._channels: OrderedDict[str, _LocalChannel] = OrderedDict()  # oldest publish first

    def _forget_expired(self, now: float) -> None:
        while self.ttl > 0 and self._channels:
            name, oldest = next(iter(self._channels.items()))
            if now - oldest.published_at < self.ttl:
                return
            del self._channels[name]

    def append(self, channel: str, event: str, data: Any) -> int:
        now = karu_date.now().timestamp()
        self._forget_expired(now)
        entry = self._channels.get(channel)
        if entry is None:
            entry = _LocalChannel(int(now * 1000), now, deque(maxlen=self.size))
            self._channels[channel] = entry
        entry.seq += 1
        entry.published_at = now
        entry.frames.append((entry.seq, event, data))
        self._channels.move_to_end(channel)
        return entry.seq

    async def since(self, channel: str, since_seq: int | None) -> HistoryWindow:
        self._forget_expired(karu_date.now().timestamp())
        entry = self._channels.get(channel)
        if entry is None:
            return window_from(0, since_seq, [])
        frames = [] if since_seq is None else [f for f in entry.frames if f[0] > since_seq]
        return window_from(entry.seq, since_seq, frames)


class RedisHistory:
    """Redis-backed history: sequenced publish (Lua) and ``since`` reads (MULTI GET+XRANGE)."""

    def __init__(
        self, client: Callable[[], Any], *, prefix: str, size: int, ttl: float = 86400.0
    ) -> None:
        if int(size) < 1:
            raise ValueError("RedisHistory size must be >= 1.")
        self._client = client
        self.prefix = prefix
        self.size = int(size)
        self.ttl_ms = max(0, int(float(ttl) * 1000))
        self._script: Any = None
        self._script_owner: Any = None

    def keys(self, channel: str) -> tuple[str, str]:
        return f"{self.prefix}:seq:{channel}", f"{self.prefix}:hist:{channel}"

    async def publish(self, pubsub_channel: str, channels: tuple[str, ...], body: str) -> list[int]:
        """Assign one seq per channel, store the message, and publish it atomically."""
        client = self._client()
        if self._script is None or self._script_owner is not client:
            self._script, self._script_owner = client.register_script(PUBLISH_LUA), client
        keys = [key for channel in channels for key in self.keys(channel)]
        args = [pubsub_channel, body, str(self.size), str(self.ttl_ms)]
        return [int(seq) for seq in await self._script(keys=keys, args=args)]

    async def since(self, channel: str, since_seq: int | None) -> HistoryWindow:
        seq_key, hist_key = self.keys(channel)
        if since_seq is None:
            raw = await self._client().get(seq_key)
            return window_from(int(raw) if raw is not None else 0, None, [])
        async with self._client().pipeline(transaction=True) as pipe:
            pipe.get(seq_key)
            pipe.xrange(hist_key, f"{since_seq + 1}-0", "+", count=self.size)
            raw, rows = await pipe.execute()
        frames: list[tuple[int, str, Any]] = []
        for entry_id, fields in rows:
            body = fields.get(b"m", fields.get("m"))
            try:
                decoded = decode_json(decode_redis_text(body))
            except (ValueError, TypeError):
                continue
            if isinstance(decoded, dict) and isinstance(decoded.get("event"), str):
                seq = int(decode_redis_text(entry_id).split("-", 1)[0])
                frames.append((seq, decoded["event"], decoded.get("data")))
        return window_from(int(raw) if raw is not None else 0, since_seq, frames)
