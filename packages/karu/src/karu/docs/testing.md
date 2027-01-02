# Testing

`karu.testing` provides zero-global-state test clients, database rollback isolation, Inertia assertions, subsystem fakes, and reusable driver contract suites.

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
3. **Tier 3 — Live server (real TCP socket):** `async with live_server(options_or_app, env=None, host="127.0.0.1", port=0, startup_timeout=10.0) as server:` runs the app under uvicorn in the test's event loop on a free port (same `read_testing_env(env)` defaults as `TestClient`, full ASGI lifespan), waits until it accepts connections, and shuts it down gracefully on exit. `LiveServer` exposes `.url` (`http://127.0.0.1:<port>`), `.ws_url`, `.url_for(path)`, `.port` and `.app`. Hit it with `httpx2.AsyncClient`, `websockets` or Playwright. It never touches signal handlers. For a separately-deployed process (`karu serve` in a subprocess), poll `/up` yourself.

```python
import httpx2

from karu.testing import live_server


async def test_over_tcp() -> None:
    async with (
        live_server(create_options()) as server,
        httpx2.AsyncClient(base_url=server.url) as http,
    ):
        assert (await http.get("/up")).status_code == 200
```

## `TestClient` Helpers & `TestResponse` Assertions

`TestClient` helpers:

- HTTP: `request`, `get`, `post`, `post_json`, `put`, `put_json`, `patch`, `patch_json`, `delete`, `delete_json` (all `*_json` helpers accept positional `data` or `json=`; `None` encodes JSON `null`; omitted body sends `{}` for POST/PUT/PATCH and no body for DELETE), `options`, `head`, `with_precognition(validate_only=None)` (returns a `PrecognitionClient` with `request`, `post`, `post_json`, `put`, `put_json`, `patch`, `patch_json`, `delete`, `delete_json`).
- Inertia: `inertia(component=None, only=None, except_=None, error_bag=None, csrf=True)` returns an `InertiaClient` (`request`, `get`, `post`, `put`, `patch`, `delete`) that sends `X-Inertia: true` plus the app's *current* `X-Inertia-Version` (which depends on whether `public/build/manifest.json` exists, so never hard-code it) — `await client.inertia().get("/")`; `only`/`except_` make a partial reload of `component`. On state-changing requests (`POST`, `PUT`, `PATCH`, `DELETE`), any `XSRF-TOKEN` cookie in the jar is automatically mirrored into `X-XSRF-TOKEN` (matching Inertia's browser client); pass `csrf=False` or an explicit `X-XSRF-TOKEN` header to test CSRF rejection. `inertia_headers(extra=None)` returns the base Inertia headers as a dict.
- Streaming: `async with client.stream(method, url, **kwargs) as res:` returns once the headers arrive and reads the body incrementally — `res.sse()` yields `ServerSentEvent`s (`.event` (default `"message"`), `.data`, `.id`, `.retry`, `.json()`), plus `aiter_bytes()`, `aiter_lines()` and `aread()`; status/header assertions work immediately. Leaving the block disconnects the client (the app sees `http.disconnect`), so endless `event_stream()` responses are fine; wrap reads in `asyncio.timeout(...)` to bound a test. Plain `client.get()` buffers the whole body and never returns for an endless stream.
- Lifecycle & time: `travel(delta_or_dt_or_seconds)` (timedelta, datetime, or a number of seconds; anything else raises `TypeError`), `freeze_time(dt=None)`, `wait_background(timeout=None)` (also awaits in-flight `cache.flexible()` background refreshes), `tick(name)` (run a registered `Tick` once; ticks never autostart under TestClient), `scope(with_finish=True)`, `get_route(name, *params, **named)`.
- DB & CLI: `refresh_database(seed=False, statement_savepoints=True, fresh=False, scope=True)`, `seed_once(seeders=None, mute_events=False)`, `command()` (returns `CommandTester`; chain `.answer(*values)` for interactive prompts and `.answer_search(*values)` for search prompts, then invoke `await client.command().answer("yes").run("schedule:list")` to get a `CommandResult`).
- Request modes: `acting_as(user)`, `without_csrf()` and `as_browser()` (see below).
- Bodies are keyword arguments: `post(url, data=...)` sends a form, `json=...` or `post_json(url, data)` sends JSON.
- Fakes & lottery: `fake_events(except_=())`, `fake_queue()`, `fake_disk(name=None)`, `fake_http()`, `fake_process()`, `fake_mail()`, `fake_broadcast()`, `features()` / `fake_features()`, `fake_notifications()`, `fake_push()`, `fake_search()`, `fake_ai()`, `fake_workflows()`, `lottery(sequence)`.
- WebSockets: `async with client.websocket(path, headers=None, cookies=None, timeout=5.0) as ws:` drives a WebSocket route in-process (sends the client's cookie jar and honors `acting_as()`, so session/guard auth applies) with `send_text`/`send_json`/`send_bytes`, `receive`/`receive_text`/`receive_json`, and `close(code)`. A server close (or a rejected handshake on enter) raises `WebSocketClosed` with `.code`.

`TestResponse` assertions:

- Status & headers: `assert_status`, `assert_ok`, `assert_created`, `assert_no_content`, `assert_not_found`, `assert_forbidden`, `assert_unauthorized`, `assert_unprocessable`, `assert_redirect`, `assert_header`, `assert_cookie`.
- AI chat: `chat_text()` returns the answer of an `ai.chat()` stream with its pieces joined (`assert "42" in res.chat_text()`); `assert_see` reads the raw stream, where the answer is split. A stream that reports an error fails.
- Body & JSON: `assert_see`, `assert_dont_see`, `assert_see_text`, `assert_dont_see_text`, `assert_see_text_in_order`, `assert_json` (exact), `assert_json_subset(expected, path=None)` (recursive: objects may have extra keys, lists match element-wise), `assert_json_fragment(mapping)` (some object anywhere in the body contains it), `assert_json_path(path, value)`, `assert_json_missing_path(path)`, `assert_json_count(n, path=None)`.
- Validation, session & Inertia: `assert_successful_precognition`, `assert_validation_errors(fields=None, *, status=422, bag="default", response_key="errors")`, `assert_session_has`, **`assert_inertia(component=None)`** (supports `.where(...)`, `.flash(...)`, `.has_live(key, *, channel=None, event=None)` for `karu.inertia.live()` props, where `channel` includes its `private-` or `presence-` prefix, `.props`, and `.page`).
- **JSON paths** are dotted strings (`"data.items.0.id"`); escape a literal dot with a backslash (`r"errors.lines\.1\.account_id"`) or pass a list (`["errors", "lines.1.account_id"]`, integers index lists). `assert_validation_errors(response_key=...)` takes the same path for custom error envelopes (`response_key="error.fields"`; `None` when the body itself is the errors map).
- **Failure messages** of every status assertion (`assert_status`, `assert_ok`, `assert_redirect`, …) include `X-Karu-Reason` (e.g. `csrf-token-mismatch`, `inertia-version-mismatch`), `Location`/`X-Inertia-Location`, and a body excerpt; `resp.diagnostics()` returns that text. `assert_inertia()` failures name the status and redirect when the response is not an Inertia page (a `409` means a stale `X-Inertia-Version` — use `client.inertia()`), and a wrong component lists the actual component and prop keys.

> Note: `assert_inertia()` is a method on `TestResponse` (backed by `karu.testing._inertia.AssertableInertia`), not a top-level function in `karu.testing`. `TestResponse` exposes raw bytes on `.content` (not `.body`). On `TestClient`, `client.app` is a property (`client.app.config`, `client.app.env`), whereas `client.config()` and `client.env()` are methods. `read_testing_env()` (used when `Options.env` is unset) provides a fixed, non-secret `APP_KEY`, so encrypted cookies, sessions and signed URLs work as-is; pass `env={"APP_KEY": generate_key()}` only when a test needs its own key. Use `client.set_cookie(name, value, *, domain="", path="/")` and `client.clear_cookies()` to manage the client cookie jar (or pass per-request `cookies={...}`).
>
> **HTML / SSR assertions with `TestClient`:** `httpx2` sends `Accept: */*` by default, and `wants_json_accept("*/*")` returns `True`. Use `client.as_browser()` (or pass `headers={"Accept": "text/html"}`) when asserting classic HTML browser behavior: `Authenticate` redirects to `/login` (instead of `401` JSON), validation errors flash + `303` redirect (instead of `422` JSON), and errors render HTML pages (instead of JSON).
>
> **`TestClient` `base_url`, `TrustHosts` and production boot checks:** `TestClient` defaults to `base_url="http://localhost"`. When testing with `APP_ENV=production` and a non-localhost `APP_URL` (for example `APP_URL=http://testserver`), `TrustHosts` returns `400 Untrusted host header.` unless you pass `TestClient(app, base_url="http://testserver")` or an explicit `Host: testserver` header. `TestClient` runs `App` startup without production server guards (`APP_KEY`, `DB_URL`) so tests can exercise production HTTP/log behavior; use `run_lifespan(app)` or `app.check_production()` when testing production boot requirements.
>
> **Session cookies and `Secure`:** `SESSION_SECURE_COOKIE` defaults to `true` everywhere (testing included), so session/`XSRF-TOKEN` cookies carry `Secure`. Like a browser, the `TestClient` cookie jar treats `localhost`, `*.localhost` and loopback IPs as a secure context and sends `Secure` cookies back over `http://`, so the default `base_url="http://localhost"` logs in and posts CSRF-protected forms with no extra settings. With a non-loopback plain-http `base_url` (e.g. `http://testserver`) such cookies are dropped and `TestClient` emits a `UserWarning` naming the cookie; use `https://testserver` or set `SESSION_SECURE_COOKIE=false`.
>
> **Session snapshots:** For requests that run through `StartSession`, `TestClient` automatically attaches the persisted session snapshot to `TestResponse`, so `resp.assert_session_has(...)` and `resp.assert_validation_errors(...)` work directly on both redirect and non-redirect responses.

## `acting_as()`, `without_csrf()` and `as_browser()`

```python
async with TestClient(app) as client:
    with client.acting_as(user):  # a user, a raw user id, or None to clear
        (await client.get("/dashboard")).assert_ok()
    with client.without_csrf():  # skip ValidateCSRFToken inside the block only
        (await client.post("/submit", json={})).assert_ok()
    with client.as_browser():  # ask for pages, as a browser does
        (await client.get("/dashboard")).assert_redirect("/login")
```

- `acting_as(user)` counts as a login for that class of user only, so a guard for another class refuses it; a raw id counts for every guard. It seeds `session.user_id` for each request in `StartSession`, so your real guard (`Authenticate(guard)`, `SessionGuard.authenticate_request`) resolves the user with no login round trip. It needs `StartSession` in the route's middleware stack, is applied immediately (call `acting_as(None)` to clear) and also works as a context manager that restores the previous identity. The identity is never persisted to the session store, so clearing it logs the client out again. Objects without an `auth_id()` or an `id` raise `TypeError`.
- **Token and other `via()` guards:** when no resolver finds a user, `acting_as(user)` logs in with the object you pass, so no real token is needed. A `via()` guard can't tell which type it expects, so pass what your resolver returns; a raw id can't log in to it. A token that a resolver accepts still wins.
- **API tokens:** `acting_as(user, scopes=["orders:read"])` signs in with a token of that user that has only those scopes. Without `scopes`, the user has every scope, as with a session. For a token of no user, pass one: `acting_as(ApiToken("ci", "ci", ("orders:read",)))`.
- A request can be chained on each: `await client.without_csrf().post_json("/submit", {})`. For both at once, write `with client.without_csrf(), client.acting_as(user):`. Outside a `with` block, the setting stays on for later requests.
- `without_csrf()` skips `ValidateCSRFToken` only while active (context manager; applied immediately). CSRF stays enforced by default so security tests remain honest. `acting_as()` and `without_csrf()` travel as ASGI scope flags set only by `TestClient`; a real server never sets them.
- `as_browser()` sends `Accept: text/html` in place of the default `*/*`. Requests with a JSON body, such as `post_json()`, or with an `Accept` header of their own stay as they are.

## `RefreshDatabase`

Use `async with client.refresh_database(seed=False, statement_savepoints=True, fresh=False, scope=True):` or `RefreshDatabase(app_or_db, ..., migrations=None, seeders=None, fresh=False, scope=True)`. On first entry per database it runs pending migrations (and optional `seed_once()`), strips read replicas, wraps the test in a primary transaction with statement savepoints, and rolls back automatically on exit. What a request leaves for later, with `karu.background()`, `karu.on_finish()` or `request.after_response()`, uses that transaction too, unless it was registered inside `without_transaction()` or a transaction that the test has open waits for it.

- **Scope included:** with a `TestClient`/`App` target the block also enters `client.scope()` (unless a scope is already active, or `scope=False`), so models, factories and `services_of()` work directly in the test body; `client.get(...)` requests inside still run in their own request scopes, against the same test transaction.
- **It does not wipe existing data.** Plain `refresh_database()` only applies *pending* migrations, so a database that already holds rows (e.g. `db:seed` demo data) leaks them into tests. `fresh=True` drops every table and re-runs all migrations the first time each database object is used (once per `TestClient`/`App`); it refuses `APP_ENV=production`.
- **Test-database convention:** `TestClient` defaults to SQLite `:memory:` (fresh per client). To test against Postgres, point `DB_URL` at a **dedicated** database — never the dev one — and let `fresh=True` reset it:

```python
import pytest

from karu.testing import TestClient, require_postgres


@pytest.fixture
async def client():
    db_url = require_postgres("postgresql://karu:karu@127.0.0.1:5432/myapp_test")
    async with (
        TestClient(create_options(), env={"DB_URL": db_url}) as c,
        c.refresh_database(fresh=True),
    ):
        yield c  # factories/models work here; everything rolls back after the test
```

`require_postgres()` reads `$KARU_TEST_POSTGRES_URL` (skipping when unreachable). `TestClient` never reads `.env`, so the dev `DB_URL` cannot leak in.

> **`after_commit` callbacks, listeners and queues:** While *only* the `RefreshDatabase` test transaction is open, `after_commit` work (`after_commit=True` listeners, `@job(after_commit=True)` dispatches, callbacks registered with `after_commit(fn)` on the current transaction scope) runs immediately, exactly as in production with no open transaction. Callbacks registered inside a nested application transaction (`async with db.transaction():`) still defer until that outermost *application* transaction commits and are discarded on rollback.

> **SQLite `:memory:`:** `sqlite+aiosqlite:///:memory:` uses one shared connection handed to one checkout at a time, so concurrent requests queue instead of failing with "cannot start a transaction within a transaction". A task that holds the connection (an open transaction) and opens a second, independent checkout will wait for `pool_timeout` (30 s) and then fail; reuse the active transaction instead.
>
> Under `client.refresh_database()` (one shared test-wrapping transaction) concurrent requests (e.g. `asyncio.gather` of several `client.get(...)`) are **serialized** on that transaction: each statement or transaction waits for the previous one. Requests that wait for each other in another way, such as with a lock, fail after 30 seconds. Outside the test transaction, two tasks sharing one transaction connection is app misuse and still raises `TransactionConcurrencyError`.

## Counting Queries

A page that sends one query per row (N+1) is fast in a test and slow in production. `assert_query_count` fails unless the block sends exactly that many queries, and lists them:

```python
from karu.testing import assert_query_count


async def test_the_list_sends_two_queries(client):
    with assert_query_count(client, 2):
        await client.get("/posts")
```

It takes a `TestClient`, an `App` or a `DB`. `record_queries(client)` gives the list of `QueryEvent` objects without checking it. Reading a relation that isn't loaded raises an error instead of sending a query, so look for loops around `session.get()`, `session.refresh()` and the query builder.

## Built-In Fakes

| Fake | `TestClient` Helper | Key Assertion Methods |
| --- | --- | --- |
| `EventFake` | `with client.fake_events(except_=()) as fake:` | `assert_dispatched`, `assert_dispatched_times`, `assert_not_dispatched`, `assert_nothing_dispatched` |
| `QueueFake` | `with client.fake_queue() as fake:` | `assert_pushed`, `assert_pushed_times`, `assert_pushed_on`, `assert_not_pushed`, `assert_nothing_pushed`, `assert_chained`, `assert_batched`, `assert_batched_job`, `assert_batched_job_times`, `assert_listener_queued(listener, pred=None)`, `assert_listener_not_queued`; read back with `pushed(Cls=None)`, `queued_listeners(listener=None)` |
| `StorageFake` | `with client.fake_disk() as disk:` | `assert_exists`, `assert_missing`, `assert_content`, `assert_size`, `assert_count` (+ full `Disk` interface) |
| `HttpFake` | `with client.fake_http() as fake:` | `fake`, `response`, `sequence`, `prevent_stray_requests`, `recorded()` (`(request, response)` tuples), `assert_sent`, `assert_sent_count`, `assert_not_sent`, `assert_nothing_sent` |
| `ProcessFake` | `with client.fake_process() as fake:` | `fake`, `result`, `sequence`, `prevent_stray_processes`, `assert_ran`, `assert_ran_times`, `assert_not_ran`, `assert_nothing_ran` |
| `BroadcastFake` | `with client.fake_broadcast() as fake:` (or `karu.testing.fake_broadcast(app_or_client)`) | `assert_broadcast(EventCls or name, on=None, times=None, where=None, queued=None, except_socket=None)`, `assert_broadcast_on(channel, event=None)`, `assert_not_broadcast`, `assert_nothing_broadcast`, `broadcasts(event=None, on=None)`, `assert_disconnected(user)`, `assert_removed_from(channel, user)` |
| `MailFake` | `with client.fake_mail() as fake:` | `assert_sent` (optional `to=`), `assert_sent_times(cls, n)` / `assert_sent_times(n)`, `assert_not_sent` (class and/or `to=`), `assert_nothing_sent` (sent only — queued mail is ignored), `assert_nothing_outgoing` (neither sent nor queued), `assert_queued` (class, predicate, or no argument, optional `to=`), `assert_queued_times(cls, n)` / `assert_queued_times(n)`, `assert_not_queued`, `assert_nothing_queued`, `assert_sent_to`, `assert_queued_to`; read back with `sent(Cls=None)` / `queued(Cls=None)` (your `Mailable`/`Email` objects; `sent(Message)` gives the built messages) and `sent_messages()` / `queued_messages()` |
| `FeatureFake` | `with client.features() as fake:` (or `client.fake_features()` / `karu.testing.fake_features(app_or_client)`) | `define`, `activate`, `activate_for_everyone`, `override`, `clear_override`, `deactivate`, `set_value`, `forget`, `assert_checked(name, *, scope=..., times=...)`, `assert_not_checked(name, *, scope=...)`, `assert_active(name, scope=None)`, `assert_inactive(name, scope=None)` |
| `NotificationFake` | `with client.fake_notifications() as fake:` (or `karu.testing.fake_notifications(app_or_client)`) | `sent(Cls=None)`, `assert_sent_to`, `assert_not_sent_to`, `assert_nothing_sent`, `assert_count` |
| `PushFake` | `with client.fake_push() as fake:` (or `karu.testing.fake_push(app_or_client)`) | `pushed(user=None)` (the `PushMessage` objects), `assert_pushed_to(user, pred=None)`, `assert_not_pushed_to`, `assert_nothing_pushed`, `assert_count`; no device is needed |
| `SearchFake` | `with client.fake_search() as fake:` (or `karu.testing.fake_search(app_or_client)`) | `indexed`, `deleted`, `flushed`, `searched`, `assert_indexed`, `assert_deleted`, `assert_flushed`, `assert_searched` |
| `AIFake` | `with client.fake_ai("answer") as fake:` (or `karu.testing.fake_ai(app_or_client, ...)`) | `prompts`, `assert_prompted(agent=None, matches=None, times=None)`, `assert_not_prompted`, `assert_nothing_prompted` |
| `WorkflowFake` | `with client.fake_workflows() as fake:` (or `karu.testing.fake_workflows(app_or_client)`) | `started` (`(run_id, workflow_name, payload)` tuples), `signaled` (`(run_id, signal_name, payload)` tuples), `cancelled` (run IDs), `assert_started`, `assert_not_started`, `assert_signaled`, `assert_cancelled`, `assert_count` |

**Predicate arity.** `EventFake`, `QueueFake` and `MailFake` predicates take one argument (the event, job or mail). `HttpFake` predicates are called as `pred(request, response)` and `ProcessFake` predicates as `pred(command, result)` (`response` is `None` for a request that raised; such requests only match with `include_errors=True`), but a one-argument predicate is also accepted: `http.assert_sent(lambda req: req.headers["If-None-Match"] == '"v1"')`, `process.assert_ran(lambda cmd: cmd.startswith("git"))`. A string is matched as a wildcard pattern against the full URL / command line.

To read what a mail contained (for example a link to follow), use `sent()`: `[mail] = fake.sent(ResetPasswordMail); url = mail.url`, or `fake.sent(Message)[0].html` for the rendered body.

`MailFake` predicates (`assert_sent(pred)`, `assert_queued(Cls, pred)`, …) receive a view of the *built* message: `m.subject`, `m.to`, `m.cc`, `m.html`, `m.has_to(email)`, … come from the resolved `Message` (so `lambda m: m.subject == "Welcome"` works for a plain `Email()`), while attributes the message lacks fall through to your `Mailable` (`m.order`), and `isinstance(m, MyMailable)` still holds.

**Every fake takes effect only inside `with` (or `async with`)**, and is removed when the block ends; its assertions keep working afterwards:

```python
with client.fake_queue() as queue, client.fake_disk() as disk:
    (await client.post_json("/reports", {"month": 5})).assert_created()
queue.assert_pushed(BuildReport)
disk.assert_exists("reports/5.csv")
```

For sequential outbound HTTP responses, call `http.sequence([...], pattern=...)` directly on `HttpFake` (not inside `http.fake({...})`):

```python
with client.fake_http() as http:
    http.sequence(
        [http.response(status=503), http.response({"ok": True})],
        pattern="https://api.example.com/*",
    )
    (await client.post("/sync")).assert_ok()
```

A forgotten `with` fails instead of letting the real service run: after `client.fake_http()` without one, the client's next request (or `scope()`, `command()`, `tick()`, `websocket()`, `seed_once()`, `refresh_database()`, or leaving the client) raises `RuntimeError`, and so does an assertion on a fake that was never entered. This holds for `client.lottery()` and `client.refresh_database()` too. Rules such as `fake()` and `prevent_stray_requests()` can be added before the block. `client.fake_disk()` replaces the app's default disk, or the one you name, and `as` gives the `StorageFake`. For upload tests, `karu.testing` also exports `fake_file` (returns a `(filename, bytes, content_type)` tuple directly) and `fake_image(name="photo.png", *, fmt=None)` (returns `(filename, bytes, content_type)` with valid PNG, JPEG, GIF, or WebP magic bytes; format defaults to the extension of `name`).

## An App's Own Structure

`contract_app_structure(app)` checks that every file under `app/` is in the standard place, has the standard shape and is used: a handler has a route and a feature test, a job is in `JOBS`, a page that a handler renders exists. A page or a `pages/` template that nothing names or imports is reported too, and so are a policy and a page builder block (in `app/blocks/`) that no other code mentions. It reads names from the code, so put a page whose name the code computes in `exempt`. It lists every problem at once, with what to do about it. New apps call it in `tests/test_standards.py`:

```python
from karu.testing import TestClient
from karu.testing.contracts import contract_app_structure


async def test_the_app_follows_its_standards(client: TestClient) -> None:
    contract_app_structure(client.app, exempt=())
```

To add it to an older app, list what differs in `exempt`, as paths from the app's root such as `"app/policies"`, and shorten the list as you go. An entry that hides nothing fails the test too.

## Framework-Level Verification (`karu.verify`)

Run `python main.py verify` (or `await assert_verified(create_options())` in a test) to verify an app end to end in an isolated temporary SQLite database without touching your local `.env` database:

```bash
uv run python main.py verify --manifest   # run all checks + print the capability manifest
uv run python main.py verify --browser    # also run headless Playwright checks & HTML snapshot report
uv run python main.py verify --report=out.html  # write self-contained HTML report
uv run python main.py verify --json       # machine-readable JSON report
uv run python main.py verify --strict     # fail on warnings (e.g. stale exemptions) too
```

It runs fresh migrations, `contract_app_structure(app)`, static `route(...)` / `redirect_route(...)` reference checks across Python and Jinja templates, live middleware hygiene checks (such as missing `ValidateCSRFToken` on state-changing web routes), and automatic ASGI probes across `guest`, `verified_user`, and `unverified_user` actors (checking `5xx` crashes, leaked template tags, broken internal links/assets, auth/verified-email/guest-only/CSRF enforcement, bad route parameters, and empty/malformed JSON payloads). With `--browser` (requiring Playwright Chromium), it also serves the app on loopback, checks console/JS/network errors on both desktop and mobile, broken images, `<meta name="viewport">` presence, and horizontal overflow (treating mobile overflow at `390×844` and missing viewport metadata as errors), and writes a self-contained HTML report with desktop (`1280×800`) and mobile (`390×844`) screenshots to `storage/verify/index.html` (disable with `--no-report`).

Configure opt-outs and custom `VerifyScenario` checks on `Options(verify=VerifyConfig(...))` (packages can also contribute scenarios via `registrar.verify_scenarios(...)`, and scenarios can call `report.add_browser_path(...)` to include seeded parameterized pages in `--browser`):

```python
from karu import Options, VerifyConfig

Options(
    verify=VerifyConfig(
        exempt_checks=(("missing-csrf", "POST /webhooks/stripe"),),
        skip_uris=("/api/long-running-export",),
    ),
)
```

Use `skip_uris` to exclude specific route URIs (or wildcard patterns) from live ASGI probe requests. An entry in `exempt_checks` that matches no finding is reported as a `stale-exemption` warning.

## A Package's Own Structure

`await contract_package(MyPackage())` registers a [package](structure-and-config.md#modular-packages-package-registrar-and-builder) on an app of its own and checks that it can't clash with an app or another package: the names of its settings, commands, routes, migrations, tables and channels start with the package's name, and no table points to a table of the app. Pass the settings that the package needs with `env={"BILLING_KEY": "test"}`. Its migrations run on an in-memory SQLite database unless `env` has another `DB_URL`; use an empty one.

## Contract Suites (`karu.testing.contracts`)

Reusable backend-agnostic contract suites verify driver and fake parity across SQLite, PostgreSQL, local/memory/S3 storage, and models:

- DB core & query: `contract_crud_and_query_builder`, `contract_db_sessions`, `contract_db_session_replicas`, `contract_orm_models`, `contract_tenant_owned`, `contract_json_decimal_and_listeners`, `contract_replicas_and_sticky`, `contract_transactions_and_savepoints`.
- Schema & migrations: `contract_schema_and_migrations`, `contract_postgres_concurrent_index`.
- Storage: `contract_disk_operations`.
- Cache, session & queue drivers: `contract_cache_store`, `contract_cache_lock`, `contract_session_store`, `contract_queue_driver`, `contract_lapsed_jobs`.
- Mail, notification & hashing drivers: `contract_mail_transport`, `contract_notification_channel`, `contract_hasher`.
- Feature stores, search engines & workflows: `contract_feature_store`, `contract_search_engine`, `contract_workflow_store`.
- Saved AI conversations: `contract_conversation_store`.
- Auth providers: `contract_users_provider`.
- Broadcasting: `contract_broadcast_driver(driver, hub, delivers=True)` — fan-out, `except_socket`, multi-channel and ordering for `local`/`redis` (and custom) drivers; `other_node=hub_b` also checks that `end_access` reaches a second server; `delivers=False` for `log`/`null`.
- Presence: `contract_broadcast_presence([hub_a, hub_b])` — rosters agree on every node, `member_added`/`member_removed` cross nodes once, several sockets of one user are one member (pass `[hub]` for the per-process `local` driver; start redis listeners first with `await app.broadcaster.start()`).
- History: `contract_broadcast_history(driver, hub, size=N)` — gap-free `seq`, `since_seq` replay without duplicates, `resume_failed` once history is trimmed (needs `BROADCAST_HISTORY=N` / `LocalDriver(hub, history=N)`).

## Live-service tests and multi-node harness

- **Skip, don't fail:** `karu.testing.require_redis()` / `require_postgres()` return `$KARU_TEST_REDIS_URL` / `$KARU_TEST_POSTGRES_URL` (or `pytest.skip` with a reason naming the variable when it is unset or the port is unreachable); `service_reachable(url)` is the underlying TCP probe. Both take an optional `default` URL used when the env var is unset (`require_postgres("postgresql://karu:karu@127.0.0.1:5432/app_test")`); the probe is TCP-only, so a reachable server with wrong credentials or database fails rather than skips. `async with postgres_schema() as url:` gives a test an empty schema of its own in that Postgres database, and drops it afterwards. `WebSocketClosed` and `WebSocketSession` are imported from `karu.testing`. The framework's own `tests/conftest.py` also converts "connection refused" failures to live services into skips, so a clone without Redis/Postgres runs green.
- **`two_apps(options=None, *, env=None, redis_url=None, db_url=None)`** boots two independent `App`/`TestClient` nodes (`AppPair`, unpackable as `a, b`) that share Redis (`redis_url` also selects `CACHE_DRIVER=redis` and `BROADCAST_DRIVER=redis`) and/or a database. Use it for cross-process behaviour: queues, locks, rate limits, caches, broadcasting. For presence across nodes set `redis_url` and `env={"BROADCAST_PREFIX": "<unique>"}`, call `await a.app.broadcaster.start()` on each node, and simulate a crashed node with `await b.app.broadcaster.driver.presence.abandon()` followed by `a.travel(ttl + 1)` and `await a.app.broadcaster.driver.presence.sweep()`.

```python
from karu.testing import require_redis, two_apps
from karu.testing.contracts import contract_cross_node_shared_state


async def test_nodes_share_state() -> None:
    async with two_apps(Options(), redis_url=require_redis()) as (a, b):
        await contract_cross_node_shared_state(a, b)  # cache, atomic increment, locks, rate limits
```

`contract_cross_node_shared_state(node_a, node_b)` lives in `karu.testing.contracts`; `:memory:` SQLite and `CACHE_DRIVER=memory` are private per node, so the contract fails against them by design.

## Testing reference notes

- **Environment defaults.** The `client` fixture of a new app sets `AppConfig.timezone` to a zone other than UTC via `Options.configure`, because a forgotten conversion would otherwise go unnoticed. `read_testing_env()` (used by `TestClient`) sets `APP_ENV=testing`, `APP_DEBUG=true`, in-memory drivers and a fixed, non-secret `APP_KEY` so `EncryptCookies` and cookie sessions work without configuration. Override any of them: `TestClient(opts, env={"APP_KEY": generate_key()})`. An explicit `APP_ENV=production` (without `APP_DEBUG`) turns debug **off**, so `X-Karu-Reason` and other diagnostics are absent, as in production; pass `APP_DEBUG=true` too if you want both.
- **`WebSocketClosed`.** `from karu.testing import WebSocketClosed` — raised by `WebSocketSession.receive_json()` etc. when the server closes the socket (`.code` is the close code, e.g. `4008` for a slow consumer). The server's close frame only becomes visible to a client after it reads again; a stalled client sees it on its next `receive`.
- **Broadcast `where=`.** `BroadcastFake.assert_broadcast(..., where=pred)` calls `pred(message)` with a `BroadcastMessage` (`.channels`, `.event`, `.data`, `.except_socket`), not the payload dict: `where=lambda m: m.data["id"] == 1`.
- **Presence shapes.** Channel authorizers for `presence-*` return `{"id": ..., "info": {...}}`; frames use that same shape with the id stringified: `karu_internal:member_added` data is `{"id": "2", "info": {...}}`, `karu_internal:member_removed` is `{"id": "2", "info": {...}}`, `karu_internal:subscription_succeeded` data is the Pusher-style roster `{"presence": {"ids": ["1", "2"], "hash": {"1": {...info}, "2": {...}}, "count": 2}}` (plus `"seq"` when history is on), not a list of members. `hub.members(channel)` / `broadcaster.members(channel)` return `ChannelMember` objects (`.id`, `.info`) sorted by id.
- **Outbound HTTP.** `HttpFake.fake("https://api.test/*", response_or_callable)` (or `fake({"https://api.test/*": response, ...})` (patterns are full-URL wildcards)); `HttpFake.response({...})` / `response(json={...})` / `response("text", status=201)`. On the real client, `post_json(url, payload=None, **kw)` POSTs `payload` as a JSON body (same as `json=`) and returns the parsed JSON reply, raising on non-2xx; `put_json`/`patch_json` likewise.
