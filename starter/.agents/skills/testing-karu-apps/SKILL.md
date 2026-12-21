---
name: testing-karu-apps
description: Test Karu apps across 3 HTTP tiers, assert Inertia pages, isolate DB tests with RefreshDatabase, use all 7 fakes, and run contract suites.
---

# Testing Karu Apps (`v0.1.0`)

Locate the bundled guide for complete reference:

```bash
uv run python -c "from karu.docs import docs_dir; print(docs_dir())"
```

Read `testing.md` inside `docs_dir()`.

## 3-Tier HTTP Testing

1. **Tier 1 — `TestClient` (in-process ASGI + lifespan):** manages `App` lifespan, clock-aware cookies, time travel (`travel()`, `freeze_time()`), background tasks (`wait_background()`), commands (`command()`), DB rollback, and fakes.

```python
from karu.testing import TestClient

async with TestClient(app) as client:
    res = await client.get("/notes")
    res.assert_ok()
    res.assert_inertia("Notes").where("notes", [])
```

2. **Tier 2 — `call_asgi` (raw ASGI 3.0 protocol):** sends raw ASGI scopes/messages and returns `ASGIResult` (`text` property, `header(name)`). Pair with `run_lifespan` for low-level streaming, SSE, `413`/`408`, disconnect, and lifespan tests.
3. **Tier 3 — Live TCP server (`uvicorn.Server`):** `v0.1.0` does not include a built-in `live_server` fixture. For socket-level or Playwright tests, run `App(options)` with `uvicorn.Server` on an ephemeral `127.0.0.1` port inside a pytest fixture and hit it with `httpx.AsyncClient` or a browser.

## `TestResponse` & Inertia Assertions

- Status/headers: `assert_status`, `assert_ok`, `assert_created`, `assert_no_content`, `assert_not_found`, `assert_forbidden`, `assert_unauthorized`, `assert_redirect`, `assert_header`, `assert_cookie`.
- Body/JSON: `assert_see`, `assert_dont_see`, `assert_see_text`, `assert_dont_see_text`, `assert_see_text_in_order`, `assert_json`, `assert_json_path`, `assert_json_count`.
- Validation/session: `assert_successful_precognition`, `assert_validation_errors`, `assert_session_has`.
- **Inertia:** `resp.assert_inertia(component=None)` is a method on `TestResponse` (not a top-level import) supporting `.where(...)`, `.flash(...)`, `.props`, and `.page`.

## `RefreshDatabase`

Isolate database tests with savepoint rollback (runs migrations once, optionally seeds once via `seed_once()`, strips read replicas, rolls back on exit):

```python
async with client.refresh_database(seed=False, statement_savepoints=True):
    assert (await client.post("/api/notes", json={"title": "Hi"})).status_code == 201
```

Use `fake_file` / `fake_image` from `karu.testing` for upload tests, and `client.lottery(sequence)` for deterministic `karu.lottery` behavior.

## All 7 Built-In Fakes

| Fake | Helper on `TestClient` | Key Assertions |
| --- | --- | --- |
| `EventFake` | `with client.fake_events(except_=()) as fake:` | `assert_dispatched`, `assert_dispatched_times`, `assert_not_dispatched`, `assert_nothing_dispatched` |
| `QueueFake` | `with client.fake_queue() as fake:` | `assert_pushed`, `assert_pushed_times`, `assert_pushed_on`, `assert_not_pushed`, `assert_nothing_pushed`, `assert_chained`, `assert_batched`, `assert_batched_job`, `assert_batched_job_times`, `assert_listener_queued(handler, pred=None)` |
| `StorageFake` | `fake = client.fake_disk(name="local")` | `assert_exists`, `assert_missing`, `assert_content`, `assert_size`, `assert_count` (+ `Disk` API) |
| `HttpFake` | `with client.fake_http() as fake:` | `fake`, `response`, `sequence`, `prevent_stray_requests`, `assert_sent`, `assert_sent_count`, `assert_not_sent`, `assert_nothing_sent` |
| `ProcessFake` | `with client.fake_process() as fake:` | `fake`, `result`, `sequence`, `prevent_stray_processes`, `assert_ran`, `assert_ran_times`, `assert_not_ran`, `assert_nothing_ran` |
| `BroadcastFake` | `with client.fake_broadcast() as fake:` | `assert_broadcast`, `assert_broadcast_on`, `assert_not_broadcast`, `assert_nothing_broadcast` |
| `MailFake` | `with client.fake_mail() as fake:` | `assert_sent`, `assert_sent_times`, `assert_not_sent`, `assert_nothing_sent`, `assert_queued`, `assert_sent_to`; read mails back with `sent(Cls)` / `queued(Cls)` |

`fake_events()`, `fake_queue()`, `fake_http()`, `fake_process()`, `fake_mail()`, and `fake_broadcast()` are context managers; drive WebSocket routes with `async with client.websocket("/ws") as ws:` (`send_json` / `receive_json`); `fake_disk()` installs immediately on `app.storage`.

## Contract Suites (`karu.testing.contracts`)

Verify parity across SQLite, PostgreSQL, storage backends, models, and fakes with reusable suites:

- DB: `contract_crud_and_query_builder`, `contract_json_decimal_and_listeners`, `contract_replicas_and_sticky`, `contract_transactions_and_savepoints`
- Schema & migrations: `contract_schema_and_migrations`, `contract_postgres_concurrent_index`
- Models: `contract_model_crud_and_refresh`, `contract_model_aggregates_and_writes`, `contract_model_relationships`, `contract_model_morphs_and_json`
- Storage: `contract_disk_operations`
