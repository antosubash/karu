---
name: testing-karu-apps
description: Test Karu apps across 3 HTTP tiers, assert Inertia pages, isolate DB tests with RefreshDatabase, use all 15 fakes, and run contract suites.
---

# Testing Karu Apps

Locate the bundled guide for complete reference:

```bash
uv run python main.py docs:search "TestClient"
uv run python -c "from karu.docs import docs_dir; print(docs_dir())"
```

Read `testing.md` inside `docs_dir()` (`karu.docs`).

## 3-Tier HTTP Testing

1. **Tier 1 — `TestClient` (in-process ASGI + lifespan):** manages `App` lifespan, clock-aware cookies, time travel (`client.travel(timedelta(minutes=10))` — mutates the clock directly, not a context manager; `client.freeze_time()`), background tasks (`wait_background()`), commands (`await client.command().run("command:name", "arg")`), DB rollback, and fakes.

```python
from karu.testing import TestClient

async with TestClient(app) as client:
    res = await client.get("/notes")
    res.assert_ok()
    res.assert_inertia("Notes").where("notes", [])
```

2. **Tier 2 — `call_asgi` (raw ASGI 3.0 protocol):** sends raw ASGI scopes/messages and returns `ASGIResult` (`text` property, `header(name)`). Pair with `run_lifespan` for low-level streaming, SSE, `413`/`408`, disconnect, and lifespan tests.
3. **Tier 3 — Live TCP server:** `async with live_server(options) as server:` (from `karu.testing`) serves the app via uvicorn on a free `127.0.0.1` port with the testing env and full lifespan; hit `server.url` with `httpx2.AsyncClient`, `websockets` or Playwright.

- **Browser, auth & CSRF helpers:**
  - `with client.as_browser():` sends browser `Accept: text/html` so auth redirects and form errors match browser flows (default `TestClient` sends `*/*` and gets API `401`/`422`).
  - `with client.acting_as(user):` (or `client.acting_as(user, scopes=["..."])`) authenticates requests without a login round trip.
  - **Sessions & CSRF just work:** the cookie jar treats `http://localhost` as a secure context (like browsers), so `Secure` session cookies come back and form POSTs with `_token` or the `X-XSRF-TOKEN` header pass. A non-loopback `http://` `base_url` drops them with a `UserWarning`. Use `with client.without_csrf():` only when testing non-CSRF behavior in isolation.
- **Inertia visits:** `await client.inertia().get("/")` sends `X-Inertia` + the current `X-Inertia-Version` (a stale/missing version gives `409`); `client.inertia(component="Posts", only=["posts"])` makes partial reloads. State-changing calls (`client.inertia().post/put/patch/delete(...)`) automatically mirror the `XSRF-TOKEN` cookie into `X-XSRF-TOKEN` once a session cookie exists (pass `csrf=False` to test CSRF rejection, which returns a `303` redirect with `X-Karu-Reason: csrf-token-mismatch` when `InertiaMiddleware(render_errors=True)` has a return URL, or `419` otherwise).
- **SSE / streams:** `async with client.stream("GET", "/events") as res: async for ev in res.sse(): ...` reads endless streams incrementally.

## `TestResponse` & Inertia Assertions

- Status/headers: `assert_status`, `assert_ok`, `assert_created`, `assert_no_content`, `assert_not_found`, `assert_forbidden`, `assert_unauthorized`, `assert_redirect`, `assert_header`, `assert_cookie`.
- Body/JSON: `assert_see`, `assert_dont_see`, `assert_see_text`, `assert_dont_see_text`, `assert_see_text_in_order`, `assert_json` (exact), `assert_json_subset`, `assert_json_fragment`, `assert_json_path`, `assert_json_missing_path`, `assert_json_count`. Paths are dotted (`"data.0.id"`), with `\.` escapes (`r"errors.lines\.1"`) or a list (`["errors", "lines.1.id"]`) for keys containing dots.
- Validation/session/AI/queries: `assert_successful_precognition`, `assert_validation_errors(fields, response_key="errors")` (`response_key="error.fields"` for custom envelopes), `assert_session_has`, `res.chat_text()` (joined `ai.chat()` reply text), `assert_query_count(client, n)` / `record_queries(client)`, `assert_translations_complete(client.app)`.
- Failed status assertions print `X-Karu-Reason` (e.g. `csrf-token-mismatch`), `Location` and a body excerpt: read them first.
- **Inertia:** `resp.assert_inertia(component=None)` is a method on `TestResponse` (not a top-level import) supporting `.where(...)`, `.flash(...)`, `.has_live(key, *, channel=None, event=None)`, `.props`, and `.page`.

## `RefreshDatabase`

Isolate database tests with savepoint rollback (runs pending migrations once, optionally seeds once via `seed_once()`, strips read replicas, rolls back on exit). The block also enters `client.scope()`, so models and factories work in the test body. It does **not** wipe existing rows: use a dedicated test database (`TestClient(opts, env={"DB_URL": ...})`) and `fresh=True` to drop and re-migrate it once:

```python
async with client.refresh_database(fresh=True):
    note = await NoteFactory().create()
    assert (await client.get(f"/api/notes/{note.id}")).status_code == 200
```

Use `fake_file` / `fake_image` from `karu.testing` for upload tests, and `client.lottery(sequence)` for deterministic `karu.lottery` behavior.

## All 15 Built-In Fakes

| Fake | Helper on `TestClient` | Key Assertions |
| --- | --- | --- |
| `EventFake` | `with client.fake_events(except_=()) as fake:` | `assert_dispatched`, `assert_dispatched_times`, `assert_not_dispatched`, `assert_nothing_dispatched` |
| `QueueFake` | `with client.fake_queue() as fake:` | `assert_pushed`, `assert_pushed_times`, `assert_pushed_on`, `assert_not_pushed`, `assert_nothing_pushed`, `assert_chained`, `assert_batched`, `assert_batched_job`, `assert_batched_job_times`, `assert_listener_queued(handler, pred=None)` |
| `StorageFake` | `with client.fake_disk() as disk:` | `assert_exists`, `assert_missing`, `assert_content`, `assert_size`, `assert_count` (+ `Disk` API) |
| `HttpFake` | `with client.fake_http() as fake:` | `fake`, `response`, `sequence`, `prevent_stray_requests`, `recorded()` (`(request, response)` tuples), `assert_sent`, `assert_sent_count`, `assert_not_sent`, `assert_nothing_sent` |
| `ProcessFake` | `with client.fake_process() as fake:` | `fake`, `result`, `sequence`, `prevent_stray_processes`, `assert_ran`, `assert_ran_times`, `assert_not_ran`, `assert_nothing_ran` |
| `BroadcastFake` | `with client.fake_broadcast() as fake:` | `assert_broadcast`, `assert_broadcast_on`, `assert_not_broadcast`, `assert_nothing_broadcast` |
| `MailFake` | `with client.fake_mail() as fake:` | `assert_sent`, `assert_sent_times`, `assert_not_sent`, `assert_nothing_sent`, `assert_queued`, `assert_sent_to`; read mails back with `sent(Cls)` / `queued(Cls)` |
| `FeatureFake` | `with client.features() as fake:` (or `client.fake_features()`) | `define`, `activate`, `activate_for_everyone`, `override`, `clear_override`, `deactivate`, `set_value`, `forget`, `assert_checked`, `assert_not_checked`, `assert_active`, `assert_inactive` |
| `SettingsFake` | `with client.settings() as fake:` (or `client.fake_settings()`) | `define`, `set`, `reset`, `reads_log`, `assert_read`, `assert_value` |
| `AuditFake` | `with client.fake_audit() as fake:` | `entries`, `clear`, `assert_recorded`, `assert_not_recorded`, `assert_nothing_recorded` |
| `NotificationFake` | `with client.fake_notifications() as fake:` | `sent(Cls=None)`, `assert_sent_to`, `assert_not_sent_to`, `assert_nothing_sent`, `assert_count` |
| `PushFake` | `with client.fake_push() as fake:` | `pushed(user=None)`, `assert_pushed_to`, `assert_not_pushed_to`, `assert_nothing_pushed`, `assert_count` |
| `SearchFake` | `with client.fake_search() as fake:` | `indexed`, `deleted`, `flushed`, `searched`, `assert_indexed`, `assert_deleted`, `assert_flushed`, `assert_searched` |
| `AIFake` | `with client.fake_ai("answer") as fake:` | `prompts`, `assert_prompted`, `assert_not_prompted`, `assert_nothing_prompted` |
| `WorkflowFake` | `with client.fake_workflows() as fake:` | `started`, `signaled`, `cancelled`, `assert_started`, `assert_not_started`, `assert_signaled`, `assert_cancelled`, `assert_count` |

`fake_events()`, `fake_queue()`, `fake_http()`, `fake_process()`, `fake_mail()`, `fake_broadcast()`, `features()` / `fake_features()`, `settings()` / `fake_settings()`, `fake_audit()`, `fake_notifications()`, `fake_push()`, `fake_search()`, `fake_ai()`, `fake_disk()` and `fake_workflows()` take effect only inside `with` (the client fails the next request otherwise); drive WebSocket routes with `async with client.websocket("/ws") as ws:` (`send_json` / `receive_json`); For tracing assertions, pass `tracer=RecordingTracer()` (from `karu.testing` or `karu.tracing`) in `Options` and inspect `tracer.spans` / `tracer.find("http.request")`.

## Contract Suites (`karu.testing.contracts`)

Verify parity across SQLite, PostgreSQL, Redis, storage, mail, queue, auth, and broadcast backends with reusable suites:

- DB: `contract_crud_and_query_builder`, `contract_json_decimal_and_listeners`, `contract_replicas_and_sticky`, `contract_transactions_and_savepoints`
- Schema & migrations: `contract_schema_and_migrations`, `contract_postgres_concurrent_index`
- Models: `contract_orm_models`
- Cache, session & rate: `contract_cache_store`, `contract_cache_lock`, `contract_session_store`, `contract_atomic_window_counter`
- Queue & batches: `contract_queue_driver`, `contract_lapsed_jobs`, `contract_batch_repository`
- Storage, mail, notification, hash, auth, features, search, workflows & AI: `contract_disk_operations`, `contract_mail_transport`, `contract_notification_channel`, `contract_hasher`, `contract_users_provider`, `contract_feature_store`, `contract_search_engine`, `contract_workflow_store`, `contract_conversation_store`
- Structure: `contract_app_structure` (used by `tests/test_standards.py`), `contract_package` (for `karu-*` packages)
- Broadcast & multi-node: `contract_broadcast_driver`, `contract_broadcast_presence`, `contract_broadcast_history`, `contract_cross_node_shared_state`

## Framework Verification (`karu.verify`) & Mobile-First UI Testing

After implementing a feature, run `uv run python main.py verify --manifest` (or call `await assert_verified(create_options())` in tests) to verify migrations, module structure, static `route(...)` references, CSRF/auth/verified-email guards, internal links/assets, and empty/malformed payload & bad-parameter boundaries in an isolated database. Fix any reported errors before finishing, and pass `--json` for machine-readable output or configure intentional opt-outs and `VerifyScenario` checks on `Options(verify=VerifyConfig(...))` (or `registrar.verify_scenarios(...)` in packages).

For any UI change (Jinja views, CSS, React/Inertia pages, or package UIs), run `uv run python main.py verify --browser` (checks desktop `1280×800` and mobile `390×844` viewports, failing on missing `<meta name="viewport">`, mobile horizontal overflow, console/JS/network errors, and broken images, and saves screenshots to `storage/verify/index.html`) and ship Playwright mobile-viewport E2E tests (`390×844` and `320×640`) verifying zero horizontal overflow, visible/reachable navigation, and `>= 44px` primary touch targets.
