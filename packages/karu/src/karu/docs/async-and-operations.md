# Async and Operations

## Events (`karu.event`)

Register listeners on `Options(listeners=[...])` or `registrar.listen(EventType, handler, after_commit=False)`.

Exports in `karu.event`:

- `Dispatcher`, `Listener` (`TypeAliasType` for `Callable[[Any], Awaitable[Any] | Any]`; use `ListenerRegistration` for listener registration metadata/records), `ListenerRegistration`, `InterceptorFn`, `QueueDispatchFn`.
- `dispatch`, `has_listeners`, `muted`.

Inspect registered listeners with the `event:list` console command.

## Tasks and Ticks (`karu.task`)

Structured concurrency helpers built on `asyncio.TaskGroup`:

- Helpers: `Group`, `TaskFn`, `both`, `each`, `first`, `go`, `map`, `run`, `sleep`, `timeout`. `both`, `map`, `first` and `timeout` are overloaded for sync and async callables, so `total, items = await task.both(count, fetch)` types each element as the awaited result (no `cast` needed).
- Periodic background loops: `Tick` and `TickRunner` (register on `Options(ticks=[...])` or `registrar.ticks(...)`, managed via `app.start_ticks()` / `await app.stop_ticks()`). `Tick(name, interval, fn, run_on_start=False)`: set `run_on_start=True` to run immediately when the loop starts instead of after one interval. Ticks start in `serve`, `queue:work`, `schedule:work` and commands with `with_ticks = True` — not in one-off commands or tests (use `await client.tick(name)`). Because every such process runs every tick, use the scheduler for once-per-fleet work.

## Lottery & Inspiring (`karu.lottery`, `karu.inspiring`)

- `karu.lottery`: `Lottery`, `odds`, `always_win`, `always_lose`, `fix` (deterministic test control via `TestClient.lottery(sequence)`).
- `karu.inspiring`: `QUOTES`, `quote()`, `quotes()`.

## Cache (`karu.cache`)

Supported `CACHE_DRIVER` values are `memory` (default), `database`, `file`, `failover` (uses Redis as primary when configured, requiring `karu[redis]`, else `FileStore`), `discard`, and `redis` (requires `karu[redis]`). For `CACHE_DRIVER=database`, Karu does not auto-provision tables or ship a `cache:table` command — create the `cache` and `cache_locks` tables in a migration:

```python
from karu.cache import create_cache_tables
from karu.schema import Schema


async def up(s: Schema) -> None:
    await create_cache_tables(s)
```

Console commands: `cache:clear` and `cache:prune` (always registered on `default_commands()`; database stores require the DB extra / `sqlalchemy`).

## Queues (`karu.queue`)

Jobs are **JSON-only** and must be registered on `Options(jobs=[...])` or `registrar.jobs(...)` (allowlisted at boot).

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

Inside `handle()`, access the active app with `from karu import current_app, require_app` (also re-exported from `karu.queue`). In handlers, jobs and commands use `require_app()` — it returns a non-optional `App` (and raises `ScopeError` outside a `UnitScope`), so no narrowing is needed; `current_app()` returns `App | None` for code that may run outside a scope.

Drivers exported by `karu.queue`:

- `SyncDriver` (default; `QUEUE_DRIVER=sync`)
- `MemoryDriver`
- `DatabaseDriver` (with `create_queue_tables`, `DatabaseBatchStore`) — call `await create_queue_tables(schema)` in a migration to create the `jobs`, `failed_jobs`, and `job_batches` tables. Setting `QUEUE_DRIVER=database` registers `DatabaseDriver` when no custom `"database"` driver is pre-registered in `options.queue_connections` (preserving any supplied driver) and always attaches `DatabaseBatchStore`.
- `RedisDriver` (requires `karu[redis]`)
- `DiscardDriver`

`QueueManager` (`app.queue`) supports:

- Single & bulk dispatch: `dispatch`, `dispatch_sync`, `bulk`, `push_raw_envelope`.
- Chains: `chain(jobs, queue=..., connection=..., catch_fn=...)` / `dispatch_chain(...)` (`Chain`).
- Batches: `batch(jobs, name="", allow_failures=False, ...)` / `dispatch_batch(..., then_fn=..., catch_fn=..., finally_fn=..., after_commit=None)` (`Batch`, `PendingBatch`, `BatchRepository`, `MemoryBatchStore`, `DatabaseBatchStore`). **Process-local callbacks:** `DatabaseBatchStore` keeps `then`, `catch`, and `finally` callbacks in an in-memory map (JSON-only; never pickled), so they only fire inside the process that dispatched the batch. In multi-process deployments (web process + separate `queue:work` process), poll batch status or dispatch a chained follow-up job instead.
- Unique jobs & middleware: `DEFAULT_UNIQUE_FOR_SECONDS`, `validate_unique_for`, `WithoutOverlapping`, `RateLimited`, `JobMiddleware`. Note that `unique=True` with shared queue drivers (`database`, `redis`) requires a shared cache store (such as Redis) to enforce uniqueness across workers.
- Lifecycle events & errors: `JobProcessing`, `JobProcessed`, `JobFailed`, `JobReleasedError`, `JobTimeoutError`, `QueueError`, `UnknownJobError`.
- Worker: `Worker` (`run()`, `stop()`, `stop_event`).

Queue console commands:

| Command | Flags / Args | Purpose |
| --- | --- | --- |
| `queue:work` | `[--once] [--stop-when-empty] [--queue=<name>] [--connection=<name>] [--max-jobs=<n>] [--concurrency=<n>]` | Process jobs from the queue |
| `queue:failed` | `[--connection=<name>] [--json]` | List failed queue jobs (UUID, job, connection, queue, exception summary, timestamp) |
| `queue:retry` | `<uuid\|all> [--connection=<name>]` | Retry a failed job or all failed jobs |
| `queue:forget` | `<uuid> [--connection=<name>]` | Delete a failed job record |
| `queue:flush` | `[--connection=<name>]` | Flush all failed queue jobs |
| `queue:clear` | `[--queue=<name>] [--connection=<name>]` | Delete all jobs from a queue |
| `make:job` | `<ClassName> [--dir=<path>]` | Scaffold a JSON-serializable job class |

## Scheduler (`karu.schedule`)

Install `karu[schedule]` for `croniter` support. Register schedules via `Options(schedule=fn)` or `registrar.schedule(fn)`:

```python
from karu.schedule import Schedule


def define_schedule(s: Schedule) -> None:
    s.command("cache:prune").hourly().on_one_server()
    s.job(DigestJob).daily_at("08:00").without_overlapping(expires_after=1800.0)
    s.call(cleanup).every_five_minutes().weekdays().between("09:00", "17:00")
```

`ScheduledTask` timing & guard methods: `cron(expr)`, `every_minute`, `every_five_minutes`, `every_ten_minutes`, `every_fifteen_minutes`, `every_thirty_minutes`, `hourly`, `hourly_at(minute)`, `daily`, `daily_at(time_str)`, `weekly`, `weekly_on(day, time_str="00:00")`, `monthly`, `weekdays`, `weekends`, `between(start, end)`, `when(pred)`, `skip(pred)`, `without_overlapping(expires_after=3600.0)`, `on_one_server()`, `name(label)`, `description(text)`. Inspect registered entries via `schedule.tasks`; each `ScheduledTask` exposes `target`, `expr`, and `description_text` (not `label` or `expression`).

Events: `ScheduledTaskStarting`, `ScheduledTaskFinished`, `ScheduledTaskFailed`.

Scheduler commands:

- `schedule:list` — list all registered tasks.
- `schedule:run` — run all due tasks once.
- `schedule:work [--interval=<sec>]` — run the scheduler loop until stopped.

## Console (`karu.console`)

Commands implement the `Command` protocol (`name: str`, `description: str`, `async def handle(self, c: ConsoleContext) -> int`). `ConsoleContext` includes injectable prompt helpers (`ask()`, `confirm()`, `confirm_to_proceed()`, `search()`) and Rich output helpers (`echo()`, `info()`, `warning()`, `error()`, `table()`). `Console` supports `--isolated` / `--isolated=<exit_code>` (backed by the app cache lock; import and implement `from karu.console.command import Isolation` to customize lock name and expiry).

Standalone `karu` CLI commands (no `App` required): `help [command]`, `list`, `info`, `key:generate [--show] [--env-file=<path>]`, `new <name> [--dir=<path>] [--force] [--api | --ssr]`.

`app.commands` holds only explicitly registered commands; `Console(app=app, commands=app.commands)` merges `default_commands()`: `route:list`, `serve`, `vendor:publish`, `event:list`, `queue:*`, `make:job`, `schedule:*`, `cache:clear`, `cache:prune`, and (when the DB extra / `sqlalchemy` is installed) `migrate`, `migrate:fresh`, `migrate:status`, `make:migration`, `schema:dump`, `db:seed`.
