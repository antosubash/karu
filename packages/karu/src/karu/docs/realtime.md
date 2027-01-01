# Realtime, WebSockets & Broadcasting

Karu ships a built-in WebSocket channel hub (`karu.reverb`) and event broadcaster (`karu.broadcast`). Every `App` owns an in-process hub at `app.reverb` (`ChannelHub`) and a broadcaster at `app.broadcaster`.

- For single-process apps, `BROADCAST_DRIVER=local` delivers directly to sockets in the current process.
- For multi-worker servers, background queue workers, or a standalone WebSocket process (`reverb:start`), set `BROADCAST_DRIVER=redis` (`karu[redis]`).
- For automatic React/Inertia prop reloads over Reverb, see [Realtime Live Props](frontend-and-inertia.md#realtime-live-props-karuinertialive).
- For one-way **Server-Sent Events (SSE)** streams from HTTP handlers (`event_stream()` and `SSEEvent`), see [Requests and Responses](http-and-routing.md#requests-and-responses-karuweb).

## Quick Setup

### 1. Mount the WebSocket Route and Auth Endpoint

Put `/ws` and `karu.broadcast.routes(router)` (`POST /broadcasting/auth`) inside the same web middleware group that sets up sessions and cookies:

```python
from karu import broadcast, reverb
from karu.routing import Router
from karu.session import EncryptCookies, StartSession, ValidateCSRFToken
from karu.web import KaruWebSocket


async def ws_endpoint(ws: KaruWebSocket) -> None:
    await reverb.serve(ws)


def web_routes(router: Router) -> None:
    web = router.middleware(EncryptCookies(), StartSession(), ValidateCSRFToken())
    web.websocket("/ws", ws_endpoint).name("ws")
    broadcast.routes(web)  # registers POST /broadcasting/auth (name: broadcasting.auth)
```

### 2. Authorize Private and Presence Channels

Channels prefixed with `private-` or `presence-` **fail closed** until you register an authorizer. Register authorizers in `app/routes/channels.py` via `registrar.channel(pattern, fn)` (or `app.reverb.authorize(pattern, fn)`):

```python
from app.models import Order, RoomMember
from karu import Registrar, auth, db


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

Authorizer rules:

- The name of the channel comes from the browser. Load the record it names and check that this user may see it; being signed in is not enough.
- Authorizers may be sync or `async`.
- Pattern parameters (`{id}`, `{room_id}`) are matched by keyword name; any remaining parameters are passed positionally.
- Use `karu.auth.user()` inside authorizers (`requester` is the `KaruWebSocket` during direct socket subscribe, or the `Request` on `POST /broadcasting/auth`).
- Return `bool` for private/public channels, or a mapping with `"id"` (or `"user_id"`) and `"info"` for presence channels (returning falsy denies with `403`).
- A public channel (no `private-`/`presence-` prefix) is open unless a registered authorizer matches its pattern.
- Channel names must be 1–200 ASCII characters of letters, digits, and `_ - = @ , . ;` (no `:`).

### 3. Broadcast Events

Opt any event into broadcasting by implementing `broadcast_on()` (the `BroadcastsOn` protocol):

```python
from dataclasses import dataclass

from app.models import Board, Card
from app.policies import edit_board
from karu import auth, broadcast, db, event, orm
from karu.broadcast import Channel, PrivateChannel
from karu.web import NotFoundError, Request, Response, json_response


@dataclass(frozen=True, slots=True)
class CardMoved:
    board_id: int
    card_id: int

    def broadcast_on(self) -> list[Channel]:
        return [PrivateChannel(f"board.{self.board_id}")]

    def broadcast_as(self) -> str:
        return "card.moved"

    def broadcast_with(self) -> dict[str, object]:
        return {"board_id": self.board_id, "card_id": self.card_id}


async def move_card(request: Request) -> Response:
    card_id = request.path_int("card")
    async with db.session(read_only=True) as session:
        board = await orm.from_route(session, Board, request)
        card = await session.get(Card, card_id)
    await auth.authorize(edit_board, board)
    if card is None or card.board_id != board.id:
        raise NotFoundError("This board has no such card.")
    # Exclude the tab that sent X-Socket-ID
    with broadcast.to_others():
        await event.dispatch(CardMoved(board_id=board.id, card_id=card.id))
    return json_response({"ok": True})
```

Optional hooks and attributes on broadcastable events:

| Hook / Attribute | Purpose |
| --- | --- |
| `broadcast_on()` | Returns a channel name, `Channel`, `PrivateChannel`, `PresenceChannel`, or a sequence of them |
| `broadcast_as()` | Event name sent to clients (defaults to the class name) |
| `broadcast_with()` | JSON payload dict (defaults to the event's JSON fields; `SecretStr` raises) |
| `broadcast_when()` | Return `False` to skip broadcasting |
| `broadcast_queued = True` | Publish via a `karu.broadcast.publish` queue job instead of inline |
| `broadcast_queue` / `broadcast_connection` | Target queue name / connection for queued broadcasts |

Other ways to broadcast:

- `await broadcast.broadcast(ev, to_others=True)` — broadcasts an event directly without running regular event listeners.
- `await broadcast.send("private-board.1", "board.refresh", {"rev": 2})` — sends an ad-hoc message immediately.
- `broadcast.socket_id()` — reads the active `X-Socket-ID` header (or current socket id) from `UnitScope`; malformed IDs are ignored.
- `broadcast.to_others()` captures the socket id at dispatch time, so after-commit and queued broadcasts preserve sender exclusion.

**Error handling on publish:** What a broadcast announces has already happened, so a publish failure (for example Redis being unreachable) is reported to the error reporter without failing the HTTP request. With `broadcast_queued = True`, a queue worker retries it (using a `database` queue does not require Redis). Calling `await app.broadcaster.publish_message(...)` directly raises on failure.

## JavaScript Client

A page without a build step, as in a `--jinja` app, uses the same client as plain JavaScript. Karu serves it in every app that has a WebSocket route or `broadcast.routes()`, so also next to a `reverb:start` of its own:

```jinja
<script src="{{ vendor_asset('karu-live', 'channels.js') }}" defer></script>
<script src="{{ asset('js/board.js') }}" defer></script>
```

```javascript
// public/js/board.js
const board = karuChannels().private("board.1"); // or karuChannels({ url: "wss://ws.example.com/ws" })
board.listen("card.moved", (card) => {
  document.querySelector(`[data-card="${card.id}"]`)?.classList.add("moved");
});
```

It has `channel()`, `private()`, `presence()` with `onMembers()`, `notifications()` and `socketId()`, authorizes and reconnects as the one below does, and sends the token from the `XSRF-TOKEN` cookie.

A React app from `karu new` has a small typed client in `resources/js/lib/karuChannels.ts`. It connects to `/ws`, authorizes `private-` and `presence-` channels at `/broadcasting/auth`, reconnects with a growing delay, and shares its socket with [live props](frontend-and-inertia.md#realtime-live-props-karuinertialive).

```tsx
import { useEffect, useState } from "react";
import { karuChannels, type Member } from "../lib/karuChannels";

const channels = karuChannels(); // or karuChannels({ url: "wss://ws.example.com/ws" })

type Who = { name: string };

export function useRoom(boardId: number) {
  const [people, setPeople] = useState<Member<Who>[]>([]);
  useEffect(() => {
    const room = channels
      .presence<Who>(`board.${boardId}`)
      .onMembers(setPeople)
      .listen<{ card_id: number }>("CardMoved", (data) => console.log(data.card_id));
    return () => room.leave();
  }, [boardId]);
  return people;
}
```

| Call | Channel |
| --- | --- |
| `channels.channel("board.1")` | `board.1` |
| `channels.private("board.1")` | `private-board.1` |
| `channels.presence("board.1")` | `presence-board.1`, with `onMembers()` |
| `channels.notifications(user.id)` | `private-users.{id}`, where [broadcast notifications](integrations-and-io.md) go |

- `listen(event, handler)` hears one event by its broadcast name, and `listenAll((event, data) => ...)` hears every event, which suits notifications, whose event name is the class name.
- The types you pass to `listen` and `presence` are your own: nothing checks them against the Python code.
- `onRefused(handler)` runs when the server refuses the channel, or takes it away with `broadcast.remove_from_channel()`. `onMembers` gets an empty list then, and while the connection is lost.
- After a logout the server closes the socket. The client connects again, and each channel is authorized again for whoever is signed in now.
- Events sent while the connection was down are not replayed. Load the current state again when it matters.
- Send `channels.socketId()` as the `X-Socket-ID` header so that `broadcast.to_others()` leaves this tab out.

Call these from an effect or an event handler, not while rendering, or [server-side rendering](frontend-and-inertia.md#server-side-rendering-for-react) fails.

## WebSocket Security and Origin Checks

WebSocket routes (`router.websocket(uri, handler)`) receive a `KaruWebSocket` inside a `UnitScope` with `ws.app`, `ws.path_params`, `ws.path_value(name)`, `ws.ip`, `ws.is_secure`, and `ws.host`:

- `TrustHosts` validation runs before the handler (untrusted `Host` closes with `1008`), untrusted `X-Forwarded-*` headers are stripped, and `route.timeout` closes with `1001`.
- Browser handshakes are checked against `Origin` to prevent cross-site WebSocket hijacking: same-origin, `APP_URL`, `BROADCAST_ALLOWED_ORIGINS` (`*` allows any), and `CORS_ALLOWED_ORIGINS` (only when `CORSConfig.allow_credentials=True`) are accepted; disallowed or duplicate `Origin` headers are closed with `1008` (`websocket-origin-not-allowed` in debug/testing). Non-browser clients without an `Origin` header are allowed.
- `reverb.serve(ws)` calls `authenticate_websocket(ws)` by default (`authenticate=True`), running the route's web/route middleware as a synthetic `GET` over the handshake headers and resolving the session user via `Options.users`.

## Reverb Wire Protocol (`karu.reverb.serve`)

When a client connects to `reverb.serve(ws, on_message=None, max_frames_per_second=20)`:

1. Server sends:
   ```json
   {"event": "karu:connection_established", "data": {"socket_id": "123456.789012"}}
   ```
   Clients pass `socket_id` back as `X-Socket-ID` on HTTP requests so `broadcast.to_others()` can exclude the originating tab.
2. Client sends JSON frames:
   - `{"event": "karu:subscribe", "data": {"channel": "...", "auth": "...", "channel_data": "...", "since_seq": 42}}`
   - `{"event": "karu:unsubscribe", "data": {"channel": "..."}}`
   - `{"event": "karu:ping"}` -> server replies `{"event": "karu:pong"}`
   - Any other event is passed to `on_message(conn, message)` (or answered with `karu:error` when unset).
3. Server replies and broadcasts:
   - `karu_internal:subscription_succeeded` (for presence: `{"presence": {"ids": [...], "hash": {...}, "count": N}}`; with history enabled, also `"seq"`)
   - `karu:subscription_error` (`{"status": 403, ...}`)
   - `karu_internal:member_added` / `karu_internal:member_removed` (presence peers)
   - `karu_internal:resume_failed` (`{"since_seq", "seq", "reason": "history_gap" | "history_disabled"}`)
   - Broadcast frames: `{"channel": "...", "event": "...", "data": ...}` (plus `"seq"` when history is on, and `"spread"` in ms when >20 subscribers share a channel on one worker).

### Handling Custom Client Messages (`on_message`)

Always validate client payloads and check that the connection is actually subscribed to the channel it names:

```python
from typing import Any

from karu import reverb
from karu.reverb import Connection
from karu.validation import validate
from karu.web import ForbiddenError, KaruWebSocket
from pydantic import BaseModel


class TypingPayload(BaseModel):
    channel: str
    is_typing: bool


async def handle_client_message(conn: Connection, message: dict[str, Any]) -> None:
    if message.get("event") == "client-typing":
        data = await validate(TypingPayload, message.get("data"))
        if data.channel not in conn.channels:
            raise ForbiddenError("Not subscribed to channel.")


async def ws_endpoint(ws: KaruWebSocket) -> None:
    await reverb.serve(ws, on_message=handle_client_message)
```

`ValidationError` and `HttpError` (such as `ForbiddenError`) send `karu:error` (`{"status", "message"}`) while keeping the socket open. Other exceptions are reported and answered with status `500`.

### Rate Limits, Outboxes, and Close Codes

Each `Connection` has a bounded outbox (`BROADCAST_OUTBOX_SIZE`, default `1024` frames) drained by its own writer task. `hub.broadcast(...)` never awaits socket I/O, so one stalled client cannot slow down other subscribers.

| Close Code | Constant | Meaning |
| --- | --- | --- |
| `1001` | — | Route timeout exceeded |
| `1003` | — | Client sent a binary frame to the JSON protocol |
| `1008` | — | Untrusted `Host` or disallowed `Origin` (`websocket-origin-not-allowed`) |
| `4001` | `ACCESS_ENDED_CLOSE` | User access was revoked (`disconnect_user`, logout, or password change) |
| `4008` | `SLOW_CONSUMER_CLOSE` | Client outbox overflowed (stalled consumer) |
| `4200` | `RECONNECT_CLOSE` | Server lost and regained Redis connectivity; client should reconnect and re-sync |

Inbound frames are paced at `max_frames_per_second` (default `20`) after a 10-second burst so frames are slowed rather than dropped.

## Channel Auth Route (`POST /broadcasting/auth`)

`POST /broadcasting/auth` accepts form or JSON fields `socket_id` and `channel_name`, runs your hub authorizers under the request's session/auth/CSRF middleware, and returns an HKDF-derived HMAC-SHA256 `{"auth": "<token>"}` (plus `"channel_data"` for presence). Tokens are valid for 5 minutes, bound to that `socket_id`, and rotation-aware with `APP_PREVIOUS_KEYS`.

## Revoking Access in Realtime

A socket is authorized when it connects and subscribes, not on every broadcast frame. End access explicitly whenever a user loses permissions:

```python
from karu import broadcast
from karu.broadcast import PresenceChannel


async def remove_from_room(room_id: int, user: object) -> None:
    await broadcast.remove_from_channel(PresenceChannel(f"room.{room_id}"), user)


async def suspend_user(user: object) -> None:
    await broadcast.disconnect_user(user)  # closes all of the user's sockets with 4001
```

- Both reach every server when `BROADCAST_DRIVER=redis`, and wait for an active DB transaction to commit.
- Update the database **first**, so if the client reconnects immediately it is refused.
- `SessionGuard` calls `disconnect_user()` automatically on logout, password change/reset, and when another user signs into the same session. Call it yourself when deleting an account, invalidating a session manually, or updating a password hash directly.
- A server whose Redis connection dropped closes all sockets with `4200` (`RECONNECT_CLOSE`) once Redis returns, prompting clients to reconnect and reload missed state.
- Keep server clocks synchronized (channel tokens created before a logout are rejected by timestamp). An expired session cookie alone does not close an already-open socket.

## Broadcast Drivers & Scaling

Configure `BROADCAST_DRIVER`:

| Driver | Behaviour |
| --- | --- |
| `local` *(default)* | In-process hub only. With `SERVER_WORKERS`/`WEB_CONCURRENCY` > 1, fails boot with `StartupError` when you set it or register a channel, and otherwise raises when something is broadcast or a socket connects. Broadcasts from queue workers or CLI commands reach no web sockets (logs a warning once). |
| `redis` | Publishes via Redis pub/sub (`BROADCAST_PREFIX`, connection `BROADCAST_REDIS_CONNECTION`). Every web/Reverb node subscribes and delivers to its local hub, honouring `except_socket`. Enables cluster-wide presence and history. |
| `log` | Logs `broadcast.published` with channels and event name. |
| `null` | Discards all broadcasts. |

### Standalone Reverb Server (`reverb:start`)

To isolate WebSockets from web workers, run a dedicated Reverb process alongside `BROADCAST_DRIVER=redis`:

```bash
uv run python main.py reverb:start --host=0.0.0.0 --port=8080 --path=/ws
```

`reverb:start` uses `stacks.reverb` middleware if configured, falling back to `stacks.web`. It supports `--reload` in development and drains gracefully on `SIGTERM`/`SIGINT`.

### Multi-Node Presence (`BROADCAST_DRIVER=redis`)

With `redis`, the driver attaches a `RedisPresence` backend to `app.reverb.presence`:

- Each socket holds an entry in `<prefix>:presence:<channel>` (ZSET scored by heartbeat timestamp).
- Multiple tabs/sockets of the same user deduplicate: `member_added` fires on the first socket, `member_removed` when the last socket leaves.
- Nodes renew heartbeats every `BROADCAST_PRESENCE_HEARTBEAT` (`10s`) and reap crashed nodes after `BROADCAST_PRESENCE_TTL` (`30s`).
- Query cluster-wide members with `await app.broadcaster.members(channel)` (returns sorted `ChannelMember` objects with `.id` and `.info`).

### Message History and Reconnect Resume

Disabled by default (`BROADCAST_HISTORY=0`). When set to `N > 0`:

- Every broadcast gets a gap-free per-channel `seq` (starting from the current timestamp in ms so restarts/expiry never reuse sequence numbers) and keeps the last `N` messages for `BROADCAST_HISTORY_TTL` (`24h`).
- On `redis`, sequence increment, capped stream write, and publish run in a single atomic Lua script.
- Reconnecting clients send `since_seq` inside `karu:subscribe`. Karu replays missed frames in order before resuming live frames without gaps or duplicates.
- If history no longer covers `since_seq`, Karu sends `karu_internal:resume_failed` (`reason: "history_gap" | "history_disabled"`), signalling the client to re-fetch state over HTTP.

## Testing Realtime and Broadcasts

### Faking Broadcasts

```python
async def test_moving_card_broadcasts(client: TestClient) -> None:
    with client.fake_broadcast() as fake:
        (await client.post_json("/api/boards/1/cards/2/move", {})).assert_ok()
    fake.assert_broadcast(
        CardMoved,
        on="private-board.1",
        where=lambda msg: msg.data["card_id"] == 2,
    )
```

Also available on `BroadcastFake`: `assert_broadcast_on`, `assert_not_broadcast`, `assert_nothing_broadcast`, `assert_disconnected(user)`, `assert_removed_from(channel, user)`.

### Driving WebSockets In-Process

```python
async def test_websocket_subscribe(client: TestClient) -> None:
    with client.acting_as(user):  # the owner of `order`
        async with client.websocket("/ws") as ws:
            hello = await ws.receive_json()
            assert hello["event"] == "karu:connection_established"

            await ws.send_json(
                {"event": "karu:subscribe", "data": {"channel": f"private-orders.{order.id}"}}
            )
            reply = await ws.receive_json()
            assert reply["event"] == "karu_internal:subscription_succeeded"
```

When writing custom `BroadcastDriver` implementations, verify them with `contract_broadcast_driver`, `contract_broadcast_presence`, and `contract_broadcast_history` in `karu.testing.contracts`.
