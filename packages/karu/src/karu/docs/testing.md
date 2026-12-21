# Testing

`karu.testing` provides zero-global-state test clients, database rollback isolation, Inertia assertions, 7 subsystem fakes, and reusable driver contract suites.

## 3-Tier HTTP Testing

1. **Tier 1 — `TestClient` (in-process ASGI + lifespan):** enters `App` lifespan explicitly, manages cookies with clock-aware expiry, controls time (`travel()`, `freeze_time()`), seeds/rolls back DB, runs commands, and installs fakes.

```python
from karu import App, Options
from karu.testing import TestClient


async def test_health() -> None:
    app = App(Options())
    async with TestClient(app) as client:
        res = await client.get("/up")
        res.assert_ok()
```

2. **Tier 2 — `call_asgi` (raw ASGI 3.0 protocol):** sends raw ASGI scopes/messages and returns `ASGIResult` (`text` property, `header(name)`). Pair with `run_lifespan` for low-level streaming/header/lifespan assertions.
3. **Tier 3 — Live server (real TCP socket):** `v0.1.0` does not ship a built-in `live_server` fixture in `karu.testing`. For browser/E2E or socket-level tests, run `App(options)` under `uvicorn.Server` on an ephemeral `127.0.0.1` port inside a pytest fixture and hit it with `httpx.AsyncClient` or Playwright.

## `TestClient` Helpers & `TestResponse` Assertions

`TestClient` helpers:

- HTTP: `request`, `get`, `post`, `post_json` (accepts positional `data` or `json=`; `None` encodes JSON `null`, omitted body sends `{}`), `put`, `patch`, `delete`, `options`, `head`, `with_precognition(validate_only=None)` (returns a `PrecognitionClient` with `request`, `post`, `post_json`, `put`, `patch`, `delete`).
- Lifecycle & time: `travel(delta_or_dt_or_seconds)` (timedelta, datetime, or a number of seconds; anything else raises `TypeError`), `freeze_time(dt=None)`, `wait_background(timeout=None)` (also awaits in-flight `cache.flexible()` background refreshes), `tick(name)` (run a registered `Tick` once; ticks never autostart under TestClient), `scope(with_finish=True)`, `get_route(name, *params, **named)`.
- DB & CLI: `refresh_database(seed=False, statement_savepoints=True)`, `seed_once(seeders=None, mute_events=False)`, `command()` (returns `CommandTester`; invoke `await client.command().run("schedule:list")` to get a `CommandResult`).
- Request modes: `acting_as(user)` and `without_csrf()` (see below).
- Fakes & lottery: `fake_events(except_=())`, `fake_queue()`, `fake_disk(name="local")`, `fake_http()`, `fake_process()`, `fake_mail()`, `fake_broadcast()`, `lottery(sequence)`.
- WebSockets: `async with client.websocket(path, headers=None, cookies=None, timeout=5.0) as ws:` drives a WebSocket route in-process (sends the client's cookie jar, so session auth applies) with `send_text`/`send_json`/`send_bytes`, `receive`/`receive_text`/`receive_json`, and `close(code)`. A server close (or a rejected handshake on enter) raises `WebSocketClosed` with `.code`.

`TestResponse` assertions:

- Status & headers: `assert_status`, `assert_ok`, `assert_created`, `assert_no_content`, `assert_not_found`, `assert_forbidden`, `assert_unauthorized`, `assert_redirect`, `assert_header`, `assert_cookie`.
- Body & JSON: `assert_see`, `assert_dont_see`, `assert_see_text`, `assert_dont_see_text`, `assert_see_text_in_order`, `assert_json`, `assert_json_path`, `assert_json_count`.
- Validation, session & Inertia: `assert_successful_precognition`, `assert_validation_errors`, `assert_session_has`, **`assert_inertia(component=None)`**.

> Note: `assert_inertia()` is a method on `TestResponse` (backed by `karu.testing._inertia.AssertableInertia`), not a top-level function in `karu.testing`. `TestResponse` exposes raw bytes on `.content` (not `.body`). On `TestClient`, `client.app` is a property (`client.app.config`, `client.app.env`), whereas `client.config()` and `client.env()` are methods. `TestClient` has no `APP_KEY` configured by default — pass `env={"APP_KEY": generate_key()}` when testing encrypted cookies, sessions, or signed URLs. Use `client.set_cookie(name, value, *, domain="", path="/")` and `client.clear_cookies()` to manage the client cookie jar (or pass per-request `cookies={...}`).
>
> **HTML / SSR assertions with `TestClient`:** `httpx` sends `Accept: */*` by default, and `wants_json_accept("*/*")` returns `True`. Pass `headers={"Accept": "text/html"}` when asserting classic HTML browser behavior: `Authenticate` redirects to `/login` (instead of `401` JSON), validation errors flash + `303` redirect (instead of `422` JSON), and errors render HTML pages (instead of JSON).
>
> **`TestClient` `base_url` and `TrustHosts`:** `TestClient` defaults to `base_url="http://localhost"`. When testing with `APP_ENV=production` and a non-localhost `APP_URL` (for example `APP_URL=http://testserver`), `TrustHosts` returns `400 Untrusted host header.` unless you pass `TestClient(app, base_url="http://testserver")` or an explicit `Host: testserver` header.
>
> **Session snapshots:** For requests that run through `StartSession`, `TestClient` automatically attaches the persisted session snapshot to `TestResponse`, so `resp.assert_session_has(...)` and `resp.assert_validation_errors(...)` work directly on both redirect and non-redirect responses.

## `acting_as()` and `without_csrf()`

```python
async with TestClient(app) as client:
    with client.acting_as(user):  # Authenticatable, a raw user id, or None to clear
        (await client.get("/dashboard")).assert_ok()
    with client.without_csrf():  # skip ValidateCSRFToken inside the block only
        (await client.post("/submit", json={})).assert_ok()
```

- `acting_as(user)` seeds `session.user_id` for each request in `StartSession`, so your real guard (`Authenticate(guard)`, `SessionGuard.authenticate_request`) resolves the user with no login round trip. It needs `StartSession` in the route's middleware stack, is applied immediately (call `acting_as(None)` to clear) and also works as a context manager that restores the previous identity. The identity is never persisted to the session store, so clearing it logs the client out again. Objects without `auth_id()` raise `TypeError`.
- `without_csrf()` skips `ValidateCSRFToken` only while active (context manager; applied immediately). CSRF stays enforced by default so security tests remain honest. Both modes travel as ASGI scope flags set only by `TestClient`; a real server never sets them.

## `RefreshDatabase`

Use `async with client.refresh_database(seed=False, statement_savepoints=True):` or `RefreshDatabase(app_or_db, ...)`. On first entry it runs pending migrations (and optional `seed_once()`), strips read replicas, wraps the test in a primary transaction with statement savepoints, and rolls back automatically on exit.

> **`after_commit` callbacks, listeners and queues:** While *only* the `RefreshDatabase` test transaction is open, `after_commit` work (`after_commit=True` listeners, `@job(after_commit=True)` dispatches, callbacks registered with `after_commit(fn)` on the current transaction scope) runs immediately, exactly as in production with no open transaction (Laravel behaves the same). Callbacks registered inside a nested application transaction (`async with db.transaction():`) still defer until that outermost *application* transaction commits and are discarded on rollback.

> **SQLite `:memory:`:** `sqlite+aiosqlite:///:memory:` uses one shared connection handed to one checkout at a time, so concurrent requests queue instead of failing with "cannot start a transaction within a transaction". A task that holds the connection (an open transaction) and opens a second, independent checkout will wait for `pool_timeout` (30 s) and then fail; reuse the active transaction instead.
>
> Under `client.refresh_database()` (one shared test-wrapping transaction) concurrent requests (e.g. `asyncio.gather` of several `client.get(...)`) are **serialized** on that transaction: each statement waits for the previous one, none fail. Outside the test transaction, two tasks sharing one transaction connection is app misuse and still raises `TransactionConcurrencyError`.

## All 7 Built-In Fakes

| Fake | `TestClient` Helper | Key Assertion Methods |
| --- | --- | --- |
| `EventFake` | `with client.fake_events(except_=()) as fake:` | `assert_dispatched`, `assert_dispatched_times`, `assert_not_dispatched`, `assert_nothing_dispatched` |
| `QueueFake` | `with client.fake_queue() as fake:` | `assert_pushed`, `assert_pushed_times`, `assert_pushed_on`, `assert_not_pushed`, `assert_nothing_pushed`, `assert_chained`, `assert_batched`, `assert_batched_job`, `assert_batched_job_times`, `assert_listener_queued(listener, pred=None)`, `assert_listener_not_queued`; read back with `pushed(Cls=None)`, `queued_listeners(listener=None)` |
| `StorageFake` | `fake = client.fake_disk(name="local")` | `assert_exists`, `assert_missing`, `assert_content`, `assert_size`, `assert_count` (+ full `Disk` interface) |
| `HttpFake` | `with client.fake_http() as fake:` | `fake`, `response`, `sequence`, `prevent_stray_requests`, `assert_sent`, `assert_sent_count`, `assert_not_sent`, `assert_nothing_sent` |
| `ProcessFake` | `with client.fake_process() as fake:` | `fake`, `result`, `sequence`, `prevent_stray_processes`, `assert_ran`, `assert_ran_times`, `assert_not_ran`, `assert_nothing_ran` |
| `BroadcastFake` | `with client.fake_broadcast() as fake:` (or `karu.testing.fake_broadcast(app_or_client)`) | `assert_broadcast(EventCls or name, on=None, times=None, where=None, queued=None, except_socket=None)`, `assert_broadcast_on(channel, event=None)`, `assert_not_broadcast`, `assert_nothing_broadcast`, `broadcasts(event=None, on=None)` |
| `MailFake` | `with client.fake_mail() as fake:` | `assert_sent`, `assert_sent_times`, `assert_not_sent`, `assert_nothing_sent` (sent only — queued mail is ignored, like Laravel), `assert_nothing_outgoing` (neither sent nor queued), `assert_queued` (class, predicate, or no argument), `assert_queued_times(cls, n)` / `assert_queued_times(n)`, `assert_not_queued`, `assert_nothing_queued`, `assert_sent_to`, `assert_queued_to`; read back with `sent(Cls=None)` / `queued(Cls=None)` (your `Mailable`/`Email` objects; `sent(Message)` gives the built messages) and `sent_messages()` / `queued_messages()` |

**Predicate arity.** `EventFake`, `QueueFake` and `MailFake` predicates take one argument (the event, job or mail). `HttpFake` predicates are called as `pred(request, response)` and `ProcessFake` predicates as `pred(command, result)` (`response` is `None` for a request that raised; such requests only match with `include_errors=True`), but a one-argument predicate is also accepted: `http.assert_sent(lambda req: req.headers["If-None-Match"] == '"v1"')`, `process.assert_ran(lambda cmd: cmd.startswith("git"))`. A string is matched as a wildcard pattern against the full URL / command line.

To read what a mail contained (for example a link to follow), use `sent()`: `[mail] = fake.sent(ResetPasswordMail); url = mail.url`, or `fake.sent(Message)[0].html` for the rendered body.

`MailFake` predicates (`assert_sent(pred)`, `assert_queued(Cls, pred)`, …) receive a view of the *built* message: `m.subject`, `m.to`, `m.cc`, `m.html`, … come from the resolved `Message` (so `lambda m: m.subject == "Welcome"` works for a plain `Email()`), while attributes the message lacks fall through to your `Mailable` (`m.order`), and `isinstance(m, MyMailable)` still holds.

`fake_events()`, `fake_queue()`, `fake_http()`, `fake_process()`, `fake_mail()`, and `fake_broadcast()` (also `async with`) are context managers; `fake_disk()` installs the fake disk immediately on `app.storage`. For upload tests, `karu.testing` also exports `fake_file` (returns a `(filename, bytes, content_type)` tuple directly) and `fake_image`.

## Contract Suites (`karu.testing.contracts`)

Reusable backend-agnostic contract suites verify driver and fake parity across SQLite, PostgreSQL, local/memory/S3 storage, and models:

- DB core & query: `contract_crud_and_query_builder`, `contract_json_decimal_and_listeners`, `contract_replicas_and_sticky`, `contract_transactions_and_savepoints`.
- Schema & migrations: `contract_schema_and_migrations`, `contract_postgres_concurrent_index`.
- Models: `contract_model_crud_and_refresh`, `contract_model_aggregates_and_writes`, `contract_model_relationships`, `contract_model_morphs_and_json`.
- Storage: `contract_disk_operations`.
- Broadcasting: `contract_broadcast_driver(driver, hub, delivers=True)` — fan-out, `except_socket`, multi-channel and ordering for `local`/`redis` (and custom) drivers; `delivers=False` for `log`/`null`.
- Presence: `contract_broadcast_presence([hub_a, hub_b])` — rosters agree on every node, `member_added`/`member_removed` cross nodes once, several sockets of one user are one member (pass `[hub]` for the per-process `local` driver; start redis listeners first with `await app.broadcaster.start()`).
- History: `contract_broadcast_history(driver, hub, size=N)` — gap-free `seq`, `since_seq` replay without duplicates, `resume_failed` once history is trimmed (needs `BROADCAST_HISTORY=N` / `LocalDriver(hub, history=N)`).

## Live-service tests and multi-node harness

- **Skip, don't fail:** `karu.testing.require_redis()` / `require_postgres()` return `$KARU_TEST_REDIS_URL` / `$KARU_TEST_POSTGRES_URL` (or `pytest.skip` with a reason naming the variable when it is unset or the port is unreachable); `service_reachable(url)` is the underlying TCP probe. Both take an optional `default` URL used when the env var is unset (`require_postgres("postgresql://karu:karu@127.0.0.1:5432/app_test")`); the probe is TCP-only, so a reachable server with wrong credentials or database fails rather than skips. `WebSocketClosed` and `WebSocketSession` are imported from `karu.testing`. The framework's own `tests/conftest.py` also converts "connection refused" failures to live services into skips, so a clone without Redis/Postgres runs green.
- **`two_apps(options=None, *, env=None, redis_url=None, db_url=None)`** boots two independent `App`/`TestClient` nodes (`AppPair`, unpackable as `a, b`) that share Redis (`redis_url` also selects `CACHE_DRIVER=redis`) and/or a database. Use it for cross-process behaviour: queues, locks, rate limits, caches, broadcasting. For presence across nodes set `env={"BROADCAST_DRIVER": "redis", "BROADCAST_PREFIX": "<unique>"}`, call `await a.app.broadcaster.start()` on each node, and simulate a crashed node with `await b.app.broadcaster.driver.presence.abandon()` followed by `a.travel(ttl + 1)` and `await a.app.broadcaster.driver.presence.sweep()`.

```python
from karu.testing import require_redis, two_apps
from karu.testing.contracts import contract_cross_node_shared_state


async def test_nodes_share_state() -> None:
    async with two_apps(Options(), redis_url=require_redis()) as (a, b):
        await contract_cross_node_shared_state(a, b)  # cache, atomic increment, locks, rate limits
```

`contract_cross_node_shared_state(node_a, node_b)` lives in `karu.testing.contracts`; `:memory:` SQLite and `CACHE_DRIVER=memory` are private per node, so the contract fails against them by design.

## Testing reference notes

- **Environment defaults.** `read_testing_env()` (used by `TestClient`) sets `APP_ENV=testing`, `APP_DEBUG=true`, in-memory drivers and a fixed, non-secret `APP_KEY` so `EncryptCookies` and cookie sessions work without configuration. Override any of them: `TestClient(opts, env={"APP_KEY": generate_key()})`. An explicit `APP_ENV=production` (without `APP_DEBUG`) turns debug **off**, so `X-Karu-Reason` and other diagnostics are absent, as in production; pass `APP_DEBUG=true` too if you want both.
- **`WebSocketClosed`.** `from karu.testing import WebSocketClosed` — raised by `WebSocketSession.receive_json()` etc. when the server closes the socket (`.code` is the close code, e.g. `4008` for a slow consumer). The server's close frame only becomes visible to a client after it reads again; a stalled client sees it on its next `receive`.
- **Broadcast `where=`.** `BroadcastFake.assert_broadcast(..., where=pred)` calls `pred(message)` with a `BroadcastMessage` (`.channels`, `.event`, `.data`, `.except_socket`), not the payload dict: `where=lambda m: m.data["id"] == 1`.
- **Presence shapes.** Channel authorizers for `presence-*` return `{"id": ..., "info": {...}}`; frames use that same shape with the id stringified: `karu_internal:member_added` data is `{"id": "2", "info": {...}}`, `karu_internal:member_removed` is `{"id": "2", "info": {...}}`, `subscription_succeeded` carries the roster of such members. `hub.members(channel)` / `broadcaster.members(channel)` return `ChannelMember` objects (`.id`, `.info`) sorted by id.
- **Outbound HTTP.** `HttpFake.fake("https://api.test/*", response_or_callable)` (or `fake({"https://api.test/*": response, ...})` (patterns are full-URL wildcards)); `HttpFake.response({...})` / `response(json={...})` / `response("text", status=201)`. On the real client, `post_json(url, payload=None, **kw)` POSTs `payload` as a JSON body (same as `json=`) and returns the parsed JSON reply, raising on non-2xx; `put_json`/`patch_json` likewise.
