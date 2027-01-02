---
name: queues-and-integrations
description: Use Karu events, tasks/ticks, queues, scheduler, local/S3 storage, HTTP client, subprocess runner, and mailers.
---

# Queues and Integrations

Locate the bundled guides for complete export lists and env vars:

```bash
uv run python main.py docs:search "workflow"
uv run python -c "from karu.docs import docs_dir; print(docs_dir())"
```

Read `async-and-operations.md`, `workflows.md`, and `integrations-and-io.md` inside `docs_dir()` (`karu.docs`). For AI agents see `ai-agents`; for WebSockets/broadcasting see `realtime-and-broadcasting`; for `karu-contrib[admin]` setup see `cli-and-reference.md`.

## Events (`karu.event`) & Tasks/Ticks (`karu.task`)

- **Events:** Register on `Options(listeners=[...])` or `registrar.listen(EventType, handler, after_commit=False)`. Emit with `dispatch(event)`; inspect with `event:list`; suppress with `muted()`.
- **Queued listeners:** `registrar.listen(Event, handler, queued=True, queue="mail", tries=5, backoff=(5, 30), timeout=20)`; in tests assert with `fake_queue()` + `queue.assert_listener_queued(handler, lambda event: ...)`.
- **Model events:** `Created`/`Updated`/... are generic (`event.model`); filter with `isinstance(event.model, Account)` or use `after_create()`-style hook methods on the model. Bulk inserts fire none.
- **Tasks:** Structured concurrency over `asyncio.TaskGroup`: `Group`, `both`, `each`, `first`, `go`, `map`, `run`, `sleep`, `timeout`.
- **Ticks:** Define periodic background loops with `Tick` / `TickRunner`, register on `Options(ticks=[...])` or `registrar.ticks(...)`, managed by `app.start_ticks()` / `await app.stop_ticks()`.
- **Lottery (`karu.lottery`):** `karu.lottery.odds(1, 10).winner(...).choose()` (control deterministically in tests with `with karu.lottery.always_win():` / `karu.lottery.always_lose():` or `client.lottery([...])`).

## Queues (`karu.queue`)

Jobs are **JSON-only** and must be allowlisted on `Options(jobs=[...])` or `registrar.jobs(...)`:

```python
from karu.queue import job


@job(
    queue="emails", tries=3, backoff=(1.0, 5.0, 30.0), timeout=60.0, unique=True, after_commit=True
)
class SendWelcomeEmail:
    def __init__(self, user_id: int) -> None:
        self.user_id = user_id

    async def handle(self) -> None: ...
```

- Drivers: `SyncDriver` (default), `MemoryDriver`, `DatabaseDriver` (`create_queue_tables`, `DatabaseBatchStore`), `RedisDriver` (requires `karu[redis]`), `DiscardDriver`.
- `QueueManager` (`app.queue`): `dispatch`, `dispatch_sync`, `bulk`, `chain` / `dispatch_chain`, `batch` / `dispatch_batch` (`then_fn`, `catch_fn`, `finally_fn`; batch/chain callbacks must be functions listed in `Options.jobs` / `app.queue.register_callback(fn)` or instances of registered jobs, so any worker process can run them; each callback is claimed by one worker, at-most-once if that worker is killed mid-callback), unique jobs (`DEFAULT_UNIQUE_FOR_SECONDS`; `unique=True` with shared queue drivers requires a shared cache store), debounced jobs (`@job(debounce_for=30, max_wait=120)` with an optional `debounce_id()` runs only the latest dispatch; same shared cache rule; ignored in chains, batches and `sync`; not together with `unique`), and middleware (`WithoutOverlapping`, `RateLimited`).
- `@job(...)` arguments always win over (inherited) class attributes. Job middleware can also be a `def middleware(self) -> list` method (runs after decorator middleware). `unique_id()` sets the unique key. Releases (`RateLimited`, `WithoutOverlapping`) do not use up `tries`. `@job(dont_retry=SomeError)` (a class or a tuple) fails the job at once after an error that another try can't fix. Look up a batch with `await app.queue.batches.find(batch_id)`. React to failures with a `JobFailed` listener. Arguments are converted back to their annotated types on the worker. Without `queue=` or `timeout=`, `QUEUE_DEFAULT` and `QUEUE_TIMEOUT` apply.
- Worker: `Worker` (`run()`, `stop()`, `stop_event`) or CLI `queue:work [--queue=high,default] [--quiet]` (logs `queue.job.processing`/`processed` with `duration_ms` at info), `queue:status`, `queue:failed`, `queue:show`, `queue:retry`, `queue:forget`, `queue:flush`, `queue:clear`, `make:job`.
- **Durable workflows (`app.workflows` / `karu.workflow`):** Deterministic replayable workflows (`Workflow`, `WorkflowContext` with `step` supporting `tries`/`backoff`/`timeout`, `fatal`, a failed step raising `StepFailedError` on every replay, `parallel`, typed `Inbox` (`receive`/`drain`), HMAC-signed `claim_token` / `verify_claim_token` / `resume_with_token`, signed `resume_url` links for emails (add their route with `karu.workflow.resume_routes(r)`; `GET` asks for confirmation, `POST` resumes), `sleep`, `wait_for_signal`, `child`, `now`, `uuid`, and `runs()` with `RunFilter`/`RunSummary`) registered via `Options(workflows=..., workflow_store=...)` or `Registrar.workflow(...)`, backed by `DatabaseWorkflowStore` (default; add `workflows_migration()` to `Options.migrations`) or `MemoryWorkflowStore` (default in tests only), driven by `karu.queue` workers. Give each step a unique name (a reused one fails the run) and make steps safe to repeat. CLI: `workflow:list`, `workflow:inspect`, `workflow:cancel`, `workflow:retry`, and `workflow:recover` / `workflow:prune` (schedule both). Events: `RunCompleted`, `RunFailed`, `RunCancelled`.

## Scheduler (`karu.schedule`)

Requires `karu[schedule]` (`croniter`) for cron expressions. Register via `Options(schedule=fn)` or `registrar.schedule(fn)`:

- `s.command(...)`, `s.job(...)`, `s.call(...)` with `timezone("Europe/London")` (default `AppConfig.timezone`), `cron`, `every_minute`, `every_five_minutes`, `hourly`, `daily`, `daily_at`, `weekly`, `monthly`, `weekdays`, `weekends`, `between`, `when`, `skip` (sync or async), `without_overlapping`, `on_one_server`. Give a function that is scheduled twice a `name(...)` each. A task may overlap itself unless it has `without_overlapping`.
- Commands: `schedule:list`, `schedule:run` (prints DONE/FAIL/skip reason per task; exits 1 if a task failed), `schedule:work [--interval=<sec>] [--quiet]`.
- Dates: `karu.dates.now()` is UTC; `today()`, `local()`, `is_today()`, `start_of_day()`/`end_of_day()` use `AppConfig.timezone` (pass `tz=` to override).

## Storage (`karu.storage`)

Access disks through `app.storage` (`StorageManager`):

- `LocalDisk`: Confined to `root` via `dir_fd` + `O_NOFOLLOW`. Serve safely with `mount_storage_routes()` / `return await disk_file(...)` / `return await disk_download(...)` (async) (every response enforces `Content-Security-Policy: sandbox; default-src 'none'`, `X-Content-Type-Options: nosniff`, and sanitized `Content-Disposition` when a `filename` is supplied).
- `S3Disk` (`S3Config`): Lazy `obstore` wrapper (`karu[storage]`) for AWS S3, MinIO, R2, or RustFS.
- `MemoryDisk`: In-memory disk for fast tests.

## HTTP Client (`karu.httpclient`), Process (`karu.process`) & Mail (`karu.mail`)

- **HTTP client (`app.http` / `karu.httpclient`):** Fluent `httpx2` wrapper (`base_url`, `with_token`, `with_headers`, `timeout`, `retry`, `with_follow_redirects()` (redirects are off by default), `as_json`, `as_form`, `as_multipart`, `attach`, `get`/`get_json`, `post`/`post_json`, `put`, `patch`, `delete`, `stream`). Use `.public_only()` for any URL that a user supplies, such as a webhook address: it refuses private and loopback addresses with `BlockedAddressError`. A `POST` or `PATCH` is not retried unless `retry(..., allow_non_idempotent=True)`. For signed webhooks, install `karu[webhooks]` (`standardwebhooks`) and sign raw `karu.jsonlib.dumps_bytes(payload)` bytes passed via `content=` (see `integrations-and-io.md#signed-webhooks`).
- **Process (`karu.process`):** Fluent async subprocess runner with timeouts and process-group cleanup (`path`, `timeout`, `idle_timeout`, `env`, `input`, `quietly`, `run`, `shell`, `start`, `start_shell`).
- **Mail (`app.mail` / `karu.mail`):** Build messages with `Email()` or `Mailable`. Transports: `LogTransport` (default), `DiscardTransport`, `MemoryTransport`, `SmtpTransport` (`karu[mail]` / `aiosmtplib`). Queue via `Mailer.queue()` / `PendingMail.queue()`. Plug into auth with `make_password_reset_sender` and `make_verification_sender`.
- **Notifications (`app.notifications` / `karu.notification`):** Multi-channel `Notification` + `Notifiable` + `ShouldQueue` (`karu.notification.send(...)`, `send_now(...)`). Built-in channels: `mail`, `database` (`notifications_migration()`), `broadcast`, `push` (`to_push()` returns a `PushMessage`; extra `karu[push]`, `push_subscriptions_migration()` and `PWA(push=...)`, see `pwa.md`), plus custom channels via `Options(notification_channels=...)` or `Registrar.notification_channel(...)`.
- **Feature flags (`app.features` / `karu.feature`):** Per-`App` scoped flags with `UnitScope`-isolated memoization (`Options(features=..., feature_store=...)`, `Registrar.feature()`). Defaults to `MemoryFeatureStore`; pass `DatabaseFeatureStore(db)` with `features_migration()` for SQL persistence. Helpers: `active`, `inactive`, `all_active`, `some_active`, `value`, `values`, `when`, `for_scope`, `for_everyone()` (`activate`/`deactivate`/`forget` for every stored scope), `override`/`clear_override` (one answer for every check), `activate`, `deactivate`, `forget`, `purge`, `flush_cache`, and CLI `feature:purge [names...]`, `feature:override <name> <on|off>` and `feature:reset <name>` (these two need `FEATURE_STORE=database`).
- **Search (`app.search` / `karu.search`):** Per-`App` `SearchManager` (`Options(search_engine=..., searchable_models=...)`, `Registrar.searchable(...)`) with fluent `app.search.query(...)`, `without_syncing_to_search()`, and CLI `search:import`, `search:flush`, `search:status`. Engines: `NullSearchEngine` (default), `MemorySearchEngine` (FTS + facets + cosine vectors), `DatabaseSearchEngine` (`search_documents_migration()`), `PgVectorSearchEngine` (`pgvector_documents_migration()`).
