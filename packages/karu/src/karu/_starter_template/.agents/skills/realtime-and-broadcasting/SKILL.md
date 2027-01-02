---
name: realtime-and-broadcasting
description: Build Karu WebSockets, Reverb channels, private/presence authorizers, broadcasting events, Redis multi-node scaling, history resume, and access revocation.
---

# Realtime, WebSockets & Broadcasting (`karu.reverb`, `karu.broadcast`)

Locate the bundled guide for full protocol and driver details:

```bash
uv run python main.py docs:search "reverb"
uv run python -c "from karu.docs import read_doc; print(read_doc('realtime.md'))"
```

Read `realtime.md` (and `http-and-routing.md`) in `karu.docs`.

## Mounting WebSockets & Channel Auth

Put `/ws` and `karu.broadcast.routes(router)` (`POST /broadcasting/auth`) inside your web middleware group so cookies, sessions, and CSRF apply:

```python
from karu import broadcast, reverb
from karu.routing import Router
from karu.web import KaruWebSocket


async def ws_endpoint(ws: KaruWebSocket) -> None:
    await reverb.serve(ws)


def register(router: Router) -> None:
    router.websocket("/ws", ws_endpoint).name("ws")
    broadcast.routes(router)
```

Register channel authorizers in `app/routes/channels.py` via `registrar.channel(pattern, fn)` (called from `app/bootstrap.py`):

```python
from karu import Registrar, auth, db

from app.models import Order, RoomMember


async def _can_view_order(requester: object, id: str) -> bool:
    user = auth.user()
    if user is None or not id.isdecimal():
        return False
    async with db.session(read_only=True) as session:
        order = await session.get(Order, int(id))
    return order is not None and order.user_id == user.id


async def _join_room(requester: object, room_id: str) -> dict[str, object] | bool:
    user = auth.user()
    if user is None or not room_id.isdecimal():
        return False
    async with db.session(read_only=True) as session:
        member = await session.get(RoomMember, (int(room_id), user.id))
    return member is not None and {"id": user.id, "info": {"name": user.name}}


def register(r: Registrar) -> None:
    r.channel("private-orders.{id}", _can_view_order)
    r.channel("presence-room.{room_id}", _join_room)
```

- `private-*` and `presence-*` channels **fail closed** without a matching authorizer.
- The browser chooses the channel's name: load the record it names and check that this user may see it. Being signed in is not enough.
- Always use `karu.auth.user()` / `karu.auth.id()` inside authorizers (works on both direct WebSocket subscribe and `POST /broadcasting/auth`).
- Channel names: 1–200 ASCII chars of letters, digits, and `_ - = @ , . ;` (no `:`).

## Broadcasting Events (`karu.broadcast`)

Implement `broadcast_on()` (`BroadcastsOn`) on any event dataclass:

```python
from dataclasses import dataclass
from karu import broadcast, event
from karu.broadcast import Channel, PrivateChannel


@dataclass(frozen=True, slots=True)
class CardMoved:
    board_id: int
    card_id: int

    def broadcast_on(self) -> list[Channel]:
        return [PrivateChannel(f"board.{self.board_id}")]


with broadcast.to_others():  # excludes sender via X-Socket-ID header
    await event.dispatch(CardMoved(board_id=1, card_id=42))
```

- Optional hooks: `broadcast_as()` (event name), `broadcast_with()` (JSON payload; `SecretStr` raises), `broadcast_when()` (`bool`), and class attrs `broadcast_queued = True`, `broadcast_queue`, `broadcast_connection`.
- Ad-hoc send: `await broadcast.send("private-board.1", "board.refresh", {"rev": 2})`.
- Inside transactions, event broadcasts wait until commit.

## Access Revocation, Scaling & Protocol

- **Revoking access:** Call `await broadcast.remove_from_channel(channel, user)` or `await broadcast.disconnect_user(user)` *after* updating the database (closes sockets with `4001` `ACCESS_ENDED_CLOSE`). `SessionGuard` disconnects automatically on logout and password change/reset.
- **Drivers (`BROADCAST_DRIVER`):** `local` (default, single process only — with `SERVER_WORKERS`/`WEB_CONCURRENCY` > 1, boot fails if it is set or a channel is registered, else publishing and sockets raise), `redis` (requires `karu[redis]`, required for multi-worker web/queue processes and standalone `reverb:start`), `log`, `null`.
- **Presence & history:** With `BROADCAST_DRIVER=redis`, presence (`await app.broadcaster.members(channel)`) is cluster-wide (`BROADCAST_PRESENCE_TTL=30s`, `BROADCAST_PRESENCE_HEARTBEAT=10s`). Set `BROADCAST_HISTORY=N` to assign gap-free `seq` numbers and support `since_seq` reconnect replay (`karu_internal:resume_failed` on gaps).
- **Custom client messages:** Pass `reverb.serve(ws, on_message=fn)`, validate `message.get("data")` with `karu.validation.validate(...)`, and verify `channel in conn.channels`.
- **Protocol events:** Handshake emits `karu:connection_established`; channel subscriptions reply with `karu_internal:subscription_succeeded` (or `karu:subscription_error` with `{"status": 403}` when authorization fails).
- **Origin check:** Browser handshakes allow same-origin, `APP_URL`, `CORS_ALLOWED_ORIGINS`, and `BROADCAST_ALLOWED_ORIGINS` (disallowed origins close with `1008`).

## Testing

```python
with client.fake_broadcast() as fake:
    (await client.post_json("/api/boards/1/cards/2/move", {})).assert_ok()
fake.assert_broadcast(CardMoved, on="private-board.1", where=lambda m: m.data["card_id"] == 2)

async with client.websocket("/ws") as ws:
    hello = await ws.receive_json()
    assert hello["event"] == "karu:connection_established"
```
