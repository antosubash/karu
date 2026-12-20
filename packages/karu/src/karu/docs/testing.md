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

- HTTP: `request`, `get`, `post`, `post_json` (accepts positional `data` or `json=`; `None` encodes JSON `null`, omitted body sends `{}`), `put`, `patch`, `delete`, `options`, `head`, `with_precognition(validate_only=None)`.
- Lifecycle & time: `travel(delta_or_dt)`, `freeze_time(dt=None)`, `wait_background(timeout=None)`, `tick(name)` (run a registered `Tick` once; ticks never autostart under TestClient), `scope(with_finish=True)`, `get_route(name, *params, **named)`.
- DB & CLI: `refresh_database(seed=False, statement_savepoints=True)`, `seed_once(seeders=None, mute_events=False)`, `command()` (returns `CommandTester`; invoke `await client.command().run("schedule:list")` to get a `CommandResult`).
- Fakes & lottery: `fake_events(except_=())`, `fake_queue()`, `fake_disk(name="local")`, `fake_http()`, `fake_process()`, `fake_mail()`, `fake_broadcast()`, `lottery(sequence)`.
- WebSockets: `async with client.websocket(path, headers=None, cookies=None, timeout=5.0) as ws:` drives a WebSocket route in-process (sends the client's cookie jar, so session auth applies) with `send_text`/`send_json`/`send_bytes`, `receive`/`receive_text`/`receive_json`, and `close(code)`. A server close (or a rejected handshake on enter) raises `WebSocketClosed` with `.code`.

`TestResponse` assertions:

- Status & headers: `assert_status`, `assert_ok`, `assert_created`, `assert_no_content`, `assert_not_found`, `assert_forbidden`, `assert_unauthorized`, `assert_redirect`, `assert_header`, `assert_cookie`.
- Body & JSON: `assert_see`, `assert_dont_see`, `assert_see_text`, `assert_dont_see_text`, `assert_see_text_in_order`, `assert_json`, `assert_json_path`, `assert_json_count`.
- Validation, session & Inertia: `assert_successful_precognition`, `assert_validation_errors`, `assert_session_has`, **`assert_inertia(component=None)`**.

> Note: `assert_inertia()` is a method on `TestResponse` (backed by `karu.testing._inertia.AssertableInertia`), not a top-level function in `karu.testing`. `TestResponse` exposes raw bytes on `.content` (not `.body`). On `TestClient`, `client.app` is a property (`client.app.config`, `client.app.env`), whereas `client.config()` and `client.env()` are methods. `TestClient` has no `APP_KEY` configured by default — pass `env={"APP_KEY": generate_key()}` when testing encrypted cookies, sessions, or signed URLs. Use `client.set_cookie(name, value, *, domain="", path="/")` and `client.clear_cookies()` to manage the client cookie jar (or pass per-request `cookies={...}`). There is no built-in `acting_as()` helper in `v0.1.0`; use a small `login()` helper in `tests/conftest.py` (CSRF fetch + `POST /login`) for authenticated feature tests.
>
> **HTML / SSR assertions with `TestClient`:** `httpx` sends `Accept: */*` by default, and `wants_json_accept("*/*")` returns `True`. Pass `headers={"Accept": "text/html"}` when asserting classic HTML browser behavior: `Authenticate` redirects to `/login` (instead of `401` JSON), validation errors flash + `303` redirect (instead of `422` JSON), and errors render HTML pages (instead of JSON).
>
> **`TestClient` `base_url` and `TrustHosts`:** `TestClient` defaults to `base_url="http://localhost"`. When testing with `APP_ENV=production` and a non-localhost `APP_URL` (for example `APP_URL=http://testserver`), `TrustHosts` returns `400 Untrusted host header.` unless you pass `TestClient(app, base_url="http://testserver")` or an explicit `Host: testserver` header.
>
> **Session snapshots:** For requests that run through `StartSession`, `TestClient` automatically attaches the persisted session snapshot to `TestResponse`, so `resp.assert_session_has(...)` and `resp.assert_validation_errors(...)` work directly on both redirect and non-redirect responses.

## `RefreshDatabase`

Use `async with client.refresh_database(seed=False, statement_savepoints=True):` or `RefreshDatabase(app_or_db, ...)`. On first entry it runs pending migrations (and optional `seed_once()`), strips read replicas, wraps the test in a primary transaction with statement savepoints, and rolls back automatically on exit.

> **Queues with `after_commit=True`:** Jobs decorated with `@job(after_commit=True)` (the default) defer enqueueing until the enclosing transaction commits. Inside `RefreshDatabase`, the outer transaction rolls back rather than committing, so `dispatch()`, `chain().dispatch()`, and `batch().dispatch()` return `None` (or a placeholder batch) unless you pass `after_commit=False`.

## All 7 Built-In Fakes

| Fake | `TestClient` Helper | Key Assertion Methods |
| --- | --- | --- |
| `EventFake` | `with client.fake_events(except_=()) as fake:` | `assert_dispatched`, `assert_dispatched_times`, `assert_not_dispatched`, `assert_nothing_dispatched` |
| `QueueFake` | `with client.fake_queue() as fake:` | `assert_pushed`, `assert_pushed_times`, `assert_pushed_on`, `assert_not_pushed`, `assert_nothing_pushed`, `assert_chained`, `assert_batched`, `assert_batched_job`, `assert_batched_job_times` |
| `StorageFake` | `fake = client.fake_disk(name="local")` | `assert_exists`, `assert_missing`, `assert_content`, `assert_size`, `assert_count` (+ full `Disk` interface) |
| `HttpFake` | `with client.fake_http() as fake:` | `fake`, `response`, `sequence`, `prevent_stray_requests`, `assert_sent`, `assert_sent_count`, `assert_not_sent`, `assert_nothing_sent` |
| `ProcessFake` | `with client.fake_process() as fake:` | `fake`, `result`, `sequence`, `prevent_stray_processes`, `assert_ran`, `assert_ran_times`, `assert_not_ran`, `assert_nothing_ran` |
| `BroadcastFake` | `with client.fake_broadcast() as fake:` (or `karu.testing.fake_broadcast(app_or_client)`) | `assert_broadcast(EventCls or name, on=None, times=None, where=None, queued=None, except_socket=None)`, `assert_broadcast_on(channel, event=None)`, `assert_not_broadcast`, `assert_nothing_broadcast`, `broadcasts(event=None, on=None)` |
| `MailFake` | `with client.fake_mail() as fake:` | `assert_sent`, `assert_sent_times`, `assert_not_sent`, `assert_nothing_sent`, `assert_queued`, `assert_sent_to` |

`fake_events()`, `fake_queue()`, `fake_http()`, `fake_process()`, `fake_mail()`, and `fake_broadcast()` (also `async with`) are context managers; `fake_disk()` installs the fake disk immediately on `app.storage`. For upload tests, `karu.testing` also exports `fake_file` (returns a `(filename, bytes, content_type)` tuple directly) and `fake_image`.

## Contract Suites (`karu.testing.contracts`)

Reusable backend-agnostic contract suites verify driver and fake parity across SQLite, PostgreSQL, local/memory/S3 storage, and models:

- DB core & query: `contract_crud_and_query_builder`, `contract_json_decimal_and_listeners`, `contract_replicas_and_sticky`, `contract_transactions_and_savepoints`.
- Schema & migrations: `contract_schema_and_migrations`, `contract_postgres_concurrent_index`.
- Models: `contract_model_crud_and_refresh`, `contract_model_aggregates_and_writes`, `contract_model_relationships`, `contract_model_morphs_and_json`.
- Storage: `contract_disk_operations`.
- Broadcasting: `contract_broadcast_driver(driver, hub, delivers=True)` — fan-out, `except_socket`, multi-channel and ordering for `local`/`redis` (and custom) drivers; `delivers=False` for `log`/`null`.
