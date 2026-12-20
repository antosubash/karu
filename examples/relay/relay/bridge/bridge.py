"""``Bridge``: a per-App service that turns Karu's single-process ChannelHub multi-node.

Lifecycle (no global state; created once per Registrar by ``karu.builder``):

* ``BridgePackage.register`` configures it and registers a supervisor ``Tick``.
* ``ensure_started()`` binds the running App (transport, wire codec) and spawns the
  pub/sub listener with ``app.background()``; it is called lazily by the WebSocket
  handler *and* by the tick, which also restarts the listener if Redis dropped it.
* ``close()`` runs from ``Registrar.on_shutdown`` (graceful presence leave + node removal).
"""

from __future__ import annotations

import asyncio
import os
from collections import Counter
from typing import Any

from karu import current_app, date, log
from karu._internal.json import encode_json_str
from karu.reverb import ChannelAuthFn, ChannelHub, ChannelMember
from relay.bridge.envelope import Envelope, WireCodec, WireError
from relay.bridge.outbox import Connection
from relay.bridge.presence import PresenceTracker, is_presence_channel
from relay.bridge.transport import MemoryBroker, MemoryTransport, Transport
from relay.settings import RelaySettings

__all__ = ["Bridge", "BridgeNotConfiguredError"]


class BridgeNotConfiguredError(RuntimeError):
    pass


class Bridge:
    def __init__(self) -> None:
        self.hub = ChannelHub()
        self.settings: RelaySettings | None = None
        self.stats: Counter[str] = Counter()
        self.latencies: list[float] = []
        self._app: Any = None
        self._transport: Transport | None = None
        self._codec = WireCodec(None)
        self._presence: PresenceTracker | None = None
        self._conns: dict[str, Connection] = {}
        self._seen: dict[str, int] = {}
        self._listening = False
        self._lock = asyncio.Lock()
        self._started_at = 0.0

    # -- registration-time API ----------------------------------------------------------------
    def configure(self, settings: RelaySettings) -> None:
        self.settings = settings

    def authorize(self, pattern: str, fn: ChannelAuthFn) -> None:
        self.hub.authorize(pattern, fn)

    # -- runtime binding ----------------------------------------------------------------------
    @property
    def node_id(self) -> str:
        return self._require_settings().node_id

    @property
    def transport(self) -> Transport:
        if self._transport is None:
            raise BridgeNotConfiguredError("Bridge is not bound to a running App yet.")
        return self._transport

    @property
    def listening(self) -> bool:
        return self._listening

    def _require_settings(self) -> RelaySettings:
        if self.settings is None:
            raise BridgeNotConfiguredError("Bridge.configure() was never called.")
        return self.settings

    def bind(self, app: Any) -> None:
        if self._app is app:
            return
        s = self._require_settings()
        self._app = app
        self._codec = WireCodec(app.encrypter if s.encrypt_wire else None)
        if s.driver == "redis":
            from relay.bridge.redis_transport import RedisTransport

            client = app.redis.from_(s.redis_connection)
            self._transport = RedisTransport(client, prefix=s.prefix, history_max=s.history_max)
        else:
            try:
                broker = app.services_of(MemoryBroker)
            except KeyError:
                broker = MemoryBroker(s.history_max)
            self._transport = MemoryTransport(broker)
        self._presence = PresenceTracker(self._transport, s.node_id, s.presence_ttl, self.publish)
        self._started_at = date.now().timestamp()

    def bind_current(self) -> None:
        """Bind to the App of the active UnitScope (no listener; enough for reads/publish)."""
        if self._app is None:
            app = current_app()
            if app is None:
                raise BridgeNotConfiguredError("Bridge needs an active UnitScope to bind.")
            self.bind(app)

    async def ensure_started(self) -> None:
        """Idempotently bind to the active App and spawn the listener background task."""
        self.bind_current()
        async with self._lock:
            if self._listening or self._app.stop_event.is_set():
                return
            self._listening = True
            self._app.background(self._listen)
        for _ in range(50):  # let the subscription settle before callers publish
            if self.stats["listener_ready"]:
                break
            await asyncio.sleep(0.01)

    async def _listen(self) -> None:
        try:
            stream = self.transport.listen(self._app.stop_event)
            self.stats["listener_starts"] += 1
            self.stats["listener_ready"] = 1
            await self._repair_all()
            async for channel, seq, blob in stream:
                await self._deliver(channel, seq, blob)
        except Exception as exc:
            self.stats["listener_errors"] += 1
            log.warning("relay.bridge.listener_failed", error=str(exc), node=self.node_id)
        finally:
            self._listening = False
            self.stats["listener_ready"] = 0

    async def _repair_all(self) -> None:
        for channel in self.hub.channels():
            last = self._seen.get(channel, 0)
            for seq, blob in await self.transport.history(channel, last, 10_000):
                await self._deliver(channel, seq, blob, repairing=True)

    async def _deliver(self, channel: str, seq: int, blob: str, *, repairing: bool = False) -> None:
        last = self._seen.get(channel, 0)
        if seq <= last:
            return
        if self.hub.connection_count(channel) == 0:
            self._seen[channel] = seq
            return
        if last and seq > last + 1 and not repairing:
            self.stats["gaps_repaired"] += 1
            for gseq, gblob in await self.transport.history(channel, last, seq - last - 1):
                await self._deliver(channel, gseq, gblob, repairing=True)
        self._seen[channel] = seq
        try:
            env = self._codec.decode(channel, seq, blob)
        except WireError as exc:
            self.stats["rejected_frames"] += 1
            log.warning("relay.bridge.frame_rejected", channel=channel, seq=seq, error=str(exc))
            return
        origin = self._conns.get(env.origin) if env.origin else None
        sent = await self.hub.broadcast(channel, env.event, env, exclude=origin)
        self.stats["delivered"] += sent
        if env.ts:
            self.latencies.append(max(0.0, date.now().timestamp() - env.ts))
            del self.latencies[:-1000]

    # -- publishing ---------------------------------------------------------------------------
    async def publish(
        self, channel: str, event: str, data: Any = None, *, origin: Connection | None = None
    ) -> int:
        """Publish to every subscriber of ``channel`` on every node; returns the room seq."""
        self.bind_current()
        env = Envelope(
            channel=channel,
            event=event,
            data=data,
            node=self.node_id,
            origin=origin.id if origin is not None else None,
            ts=date.now().timestamp(),
        )
        seq = await self.transport.publish(channel, self._codec.encode(env))
        self.stats["published"] += 1
        return seq

    # -- subscriptions ------------------------------------------------------------------------
    def attach(self, conn: Connection) -> None:
        self._conns[conn.id] = conn

    async def subscribe(
        self, conn: Connection, channel: str, *, last_seq: int | None = None
    ) -> dict[str, Any]:
        await self.ensure_started()
        auth = await self.hub.can_subscribe(channel, conn)
        if auth is False:
            return {"ok": False, "error": "forbidden"}
        member: ChannelMember | None = None
        if is_presence_channel(channel):
            if not isinstance(auth, dict) or "id" not in auth:
                return {"ok": False, "error": "presence channels need member info"}
            info = {k: v for k, v in auth.items() if k != "id"}
            member = ChannelMember(id=str(auth["id"]), info=info)
        if last_seq is not None:
            conn.begin_resume(channel, last_seq)
        self.hub.subscribe(channel, conn, member=member)
        conn.channels.add(channel)
        head = await self.transport.last_seq(channel)
        result: dict[str, Any] = {"ok": True, "channel": channel, "seq": head}
        if member is not None and self._presence is not None:
            await self._presence.join(channel, conn.id, member, origin=conn)
            result["members"] = await self._presence.members(channel)
        if last_seq is not None:
            result.update(await self._replay(conn, channel, last_seq))
        return result

    async def _replay(self, conn: Connection, channel: str, last_seq: int) -> dict[str, Any]:
        rows = await self.transport.history(channel, last_seq, 10_000)
        gap = bool(rows) and rows[0][0] > last_seq + 1
        frames = []
        for seq, blob in rows:
            try:
                frames.append(self._codec.decode(channel, seq, blob).to_frame())
            except WireError:
                self.stats["rejected_frames"] += 1
        replayed = conn.finish_resume(channel, frames)
        return {"replayed": replayed, "gap": gap}

    async def unsubscribe(self, conn: Connection, channel: str) -> None:
        self.hub.unsubscribe(channel, conn)
        conn.channels.discard(channel)
        if self._presence is not None and is_presence_channel(channel):
            await self._presence.leave(channel, conn.id)

    async def disconnect(self, conn: Connection) -> None:
        self.hub.disconnect(conn)
        self._conns.pop(conn.id, None)
        for channel in list(conn.channels):
            await self.unsubscribe(conn, channel)

    async def members(self, channel: str) -> list[dict[str, Any]]:
        self.bind_current()
        if self._presence is None:
            return []
        return await self._presence.members(channel)

    # -- supervision (Tick) -------------------------------------------------------------------
    async def supervise(self) -> dict[str, int]:
        """Tick body: (re)start listener, heartbeat presence + node record, reap dead nodes."""
        await self.ensure_started()
        s = self._require_settings()
        touched = await self._presence.heartbeat() if self._presence else 0
        await self.transport.node_heartbeat(
            s.node_id, encode_json_str(self.node_info()), date.now().timestamp(), s.presence_ttl
        )
        departed = await self._presence.reap() if self._presence else []
        return {"touched": touched, "departed": len(departed)}

    def node_info(self) -> dict[str, Any]:
        return {
            "node": self.node_id,
            "pid": os.getpid(),
            "connections": len(self._conns),
            "channels": len(self.hub.channels()),
            "started_at": self._started_at,
            "published": self.stats["published"],
            "delivered": self.stats["delivered"],
            "dropped": self.stats["dropped_consumers"],
        }

    async def nodes(self) -> list[dict[str, Any]]:
        from karu._internal.json import decode_json

        s = self._require_settings()
        self.bind_current()
        rows = await self.transport.nodes(date.now().timestamp(), s.presence_ttl)
        return [{**decode_json(info), "heartbeat": ts} for _n, info, ts in rows]

    async def close(self) -> None:
        """Shutdown hook: announce graceful leaves and deregister this node."""
        if self._transport is None or self._app is None:
            return
        try:
            # on_shutdown hooks run outside any UnitScope (FINDINGS.md #5): open one so
            # date.now()/log/current_app resolve against *this* App.
            async with self._app.scope():
                if self._presence is not None:
                    await self._presence.leave_all()
                await self._transport.node_remove(self.node_id)
        except Exception as exc:
            log.warning("relay.bridge.close_failed", error=str(exc))
        finally:
            await self._transport.close()
            self._transport, self._app, self._presence = None, None, None
