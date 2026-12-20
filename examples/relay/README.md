# Relay — multi-node chat & notification gateway on Karu

Relay runs N identical uvicorn nodes. Each node keeps Karu's in-process
`karu.reverb.ChannelHub` for local delivery and an app-level **bridge package**
(`relay/bridge/`) fans events out across nodes over Redis pub/sub, with cluster-wide
per-channel sequence numbers, bounded history for resume, TTL'd presence and a node registry.

```
 browser/websocket clients            HTTP API / inbound webhooks
     |        |        |                       |
 +---v--+ +---v--+ +---v--+    POST /api/rooms/{slug}/messages, /hooks/{id}?signature=
 |node-1| |node-2| |node-3|   (each node: Kernel -> handlers -> chat.post_message)
 |Hub   | |Hub   | |Hub   |   ChannelHub (local sockets) <- Connection (bounded outbox, 4008 drop)
 |Bridge| |Bridge| |Bridge|   Bridge service (karu.builder), supervisor Tick, on_shutdown
 +--+---+ +--+---+ +--+---+
    |  publish: EVALSHA (INCR relay:seq:<ch>; XADD relay:hist:<ch>; PUBLISH relay:ch:<ch>)
    |  listen : PSUBSCRIBE relay:ch:*  -> decode (AES-GCM, AAD=channel) -> hub.broadcast
    v
 +--------------------------- Redis DB 5 ----------------------------+
 | relay:seq:*  relay:hist:* (streams)  relay:presence:* (zset ts)    |
 | relay:nodes (zset heartbeat) relay:node:<id> (PX ttl)  karu_q:*    |
 +--------------------------------------------------------------------+
    ^                                  ^
 queue:work --queue=webhooks       schedule:work (digest, on_one_server)
 (DeliverWebhook -> httpclient,    (offline users -> mail digest)
  HMAC-signed, retries)
 Postgres `relay`: users, rooms, room_user, messages (body AES-GCM at rest), webhooks,
 integrations (secrets encrypted), jobs/failed_jobs.
```

Guarantees: per-channel order is the Redis script execution order (gap-free `seq`); a
receiving node repairs gaps from history; a reconnecting client sends
`{"action":"subscribe","channel":...,"last_seq":N}` on **any** node and gets the missed
frames (deduplicated, `gap:true` if history was trimmed); presence entries are refreshed every
`RELAY_HEARTBEAT` and reaped after `RELAY_PRESENCE_TTL` by any surviving node (exactly one
emits `presence.left`); slow consumers are dropped with close code 4008 instead of stalling
others.

## Running a cluster

```bash
cd examples/relay
cp .env.example .env && uv run --project ../.. karu key:generate --show   # paste into APP_KEY
alias relay='uv run --project ../.. python main.py'
relay migrate
relay relay:user alice alice@example.com --room=lobby      # prints "<id> <token>"
RELAY_NODE_ID=node-1 relay serve --port=8501 &
RELAY_NODE_ID=node-2 relay serve --port=8502 &
RELAY_NODE_ID=node-3 relay serve --port=8503 &
relay queue:work --queue=webhooks --concurrency=2 &         # outbound webhooks
relay schedule:work &                                       # digest (safe on every node)
relay relay:nodes                                           # live nodes table
```

Connect: `ws://127.0.0.1:8502/ws?token=<token>` then send
`{"action":"subscribe","channel":"presence-room.lobby"}` and
`{"action":"send","channel":"presence-room.lobby","body":"hi"}`. Other actions:
`unsubscribe`, `whisper` (client events, sender excluded), `ping`.

Channels: `presence-room.{slug}` (room members, presence), `private-user.{id}` (that user),
anything else is public. Authorization is fail-closed and implemented as `ChannelHub`
authorizers using `karu.auth` `Ability` policies.

HTTP (`Authorization: Bearer <token>`): `POST /api/users`, `POST /api/rooms`,
`POST /api/rooms/{slug}/join|messages|webhooks|integrations`, `GET /api/rooms/{slug}/messages|presence`,
`POST /api/users/{id}/notify`, `GET /api/bridge/nodes|stats`. Inbound webhooks: the URL
returned by `.../integrations` is a temporary signed route; the body must be signed with
`X-Relay-Timestamp` + `X-Relay-Signature: sha256=HMAC(secret, ts + "." + body)`.

## Configuration (`RELAY_*`)

`RELAY_BRIDGE` (`memory`|`redis`), `RELAY_NODE_ID`, `RELAY_PREFIX` (`relay:` — pub/sub is
global across Redis DBs), `RELAY_OUTBOX_SIZE`, `RELAY_HEARTBEAT`, `RELAY_PRESENCE_TTL`
(≥ 2× heartbeat), `RELAY_HISTORY_MAX`, `RELAY_ENCRYPT_WIRE` (needs `APP_KEY`, shared by all
nodes). Misconfiguration fails boot with one `StartupError` listing every problem.

## Tests

```bash
uv run pytest examples/relay/tests                     # everything (integration skips w/o services)
uv run pytest examples/relay/tests -m "not integration"
uv run pytest examples/relay/tests -m integration -s   # prints the latency report
uv run ruff check examples/relay && uv run ruff format --check examples/relay
uv run ty check examples/relay --extra-search-path examples/relay
```

- In-process tier: three `App`s sharing a `MemoryBroker` (injected through `Options.services`)
  driven over raw ASGI (`tests/conftest.py::AsgiWs`), `TestClient` + `RefreshDatabase` on
  SQLite, `fake_queue/fake_http/fake_mail`, `travel()` for presence expiry and signed-URL expiry,
  and `relay.bridge.contracts.contract_bridge_transport` run against Memory **and** Redis.
- Integration tier (`tests/test_relay_integration.py`): spawns 3 nodes on 8501–8503 plus a
  `queue:work` worker and a webhook receiver on 8508 against Redis DB 5 / Postgres `relay`,
  then checks cross-node order, presence, `kill -9` failover + resume, recovery, slow-consumer
  drop, and signed webhook delivery. It also runs `karu.testing.contracts` on Postgres.

See `FINDINGS.md` for framework issues found and a proposal for multi-node reverb.
