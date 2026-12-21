# Async and Operations

## Events (`karu.event`)

Register listeners on `Options(listeners=[...])` or `registrar.listen(EventType, handler, after_commit=None, name=None, queued=False, queue=None, connection=None)`.

Queued listeners run on a queue worker instead of inline:

```python
def register(r: Registrar) -> None:
    r.listen(OrderShipped, send_receipt, queued=True, connection="redis", queue="mail")
```

- `queued=True` pushes an allowlisted JSON job (`karu.event.queued_listener`) carrying the event payload; the listener runs on whichever worker pops it. `connection=` / `queue=` choose where it is pushed (default: the default connection and the job's default queue), so workers on a non-default connection pick it up.
- `after_commit` defaults to `True` for queued listeners and `False` otherwise (`registrar.listen` only; a raw `ListenerRegistration` keeps its own `after_commit=False` default).
- In `Options(listeners=[...])` use 2/3-tuples `(Event, handler[, after_commit])` for inline listeners or `ListenerRegistration(Event, handler, queued=True, queue=..., connection=..., name=...)` for queued ones; `Dispatcher.listen_queued(..., connection=...)` is the runtime equivalent.
- Boot fails fast (`StartupError`) when a queued listener names an unknown queue connection, or when `queue=`/`connection=` is passed without `queued=True`.

Exports in `karu.event`:

- `Dispatcher`, `Listener` (`TypeAliasType` for `Callable[[Any], Awaitable[Any] | Any]`; use `ListenerRegistration` for listener registration metadata/records), `ListenerRegistration`, `InterceptorFn`, `QueueDispatchFn`.
- `dispatch`, `has_listeners`, `muted`.

Inspect registered listeners with the `event:list` console command.

## Tasks and Ticks (`karu.task`)

Structured concurrency helpers built on `asyncio.TaskGroup`:

- Helpers: `Group`, `TaskFn`, `both`, `each`, `first`, `go`, `map`, `run`, `sleep`, `timeout`. `both`, `map`, `first` and `timeout` are overloaded for sync and async callables, so `total, items = await task.both(count, fetch)` types each element as the awaited result (no `cast` needed).
- Periodic background loops: `Tick` and `TickRunner` (register on `Options(ticks=[...])` or `registrar.ticks(...)`, managed via `app.start_ticks()` / `await app.stop_ticks()`). `Tick(name, interval, fn, run_on_start=False, processes=None)`: set `run_on_start=True` to run immediately when the loop starts instead of after one interval. Ticks start in `serve`, `queue:work`, `schedule:work` and commands with `with_ticks = True` — not in one-off commands or tests (use `await client.tick(name)`). Ticks are per-process heartbeats (cache warmers, gauges): by default every such process runs every tick, so 3 workers + 2 web processes run it 5 times. Place a tick with `processes=("schedule",)` / `("serve", "queue")` (kinds: `serve`, `queue`, `schedule`, or a custom command's `tick_process`/name); `app.start_ticks("queue")` starts only the ticks placed there (`None` starts all). For work that must run once per interval across the whole fleet, use the scheduler with `on_one_server()` (Laravel runs the scheduler only in `schedule:run`/`schedule:work` too).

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
- `RedisDriver` (requires `karu[redis]`). Keys are prefixed with `QUEUE_PREFIX` (default `karu_q:`, validated at boot: 1-64 chars of letters, digits and `_ - . : { }`) so several apps can share one Redis. `QUEUE_DRIVER=redis` also attaches `RedisBatchStore` (same client and prefix), so batches work on Redis. Extra Redis connections are declared by Redis connection *name*: `r.queue_connection("audit", driver="redis", redis="default", prefix="audit_q:")` (also `retry_after=`; or `Options(queue_connections={"audit": RedisQueueConnection(redis="default", prefix=...)})`). They use the app's bounded pool (`REDIS_MAX_CONNECTIONS`), are validated at boot, and close with the App; `prefix` defaults to `QUEUE_PREFIX`. Passing a ready `Driver` instance still works.
- `DiscardDriver`

`QueueManager` (`app.queue`) supports:

- Single & bulk dispatch: `dispatch`, `dispatch_sync`, `bulk`, `push_raw_envelope`.
- Chains: `chain(jobs, queue=..., connection=..., catch_fn=...)` / `dispatch_chain(...)` (`Chain`; `.catch(*callbacks)` appends).
- Batches: `batch(jobs, name="", allow_failures=False, ...)` / `dispatch_batch(..., then_fn=..., catch_fn=..., finally_fn=..., after_commit=None)` (`Batch`, `BatchOutcome`, `PendingBatch`, `BatchRepository`, `MemoryBatchStore`, `DatabaseBatchStore`, `RedisBatchStore`). `PendingBatch.then/catch/finally_(*callbacks)` append.

Batch and chain callbacks work across processes (the web process can dispatch, any `queue:work` process settles). They are stored as JSON with the batch record (in `job_batches.options` / the Redis batch hash) or in the chain's job envelope, and resolved only through the startup job allowlist — never pickled, never imported dynamically. A callback must be either:

- a **registered function**, listed in `Options(jobs=[...])` / `registrar.jobs(...)` (a function decorated with `@job(name=...)` works too) or registered with `app.queue.register_callback(fn, name=...)`. It runs inline on the worker that settles the batch/chain: `then(batch)`, `finally_(batch)`, `catch(batch)` or `catch(batch, err)` (the real exception), chain `catch(envelope, err)`. Errors are reported through the app's error reporter and not retried (matching Laravel); or
- an **instance of a registered job class**, which is dispatched as a normal queued job (with retries) on the batch's/chain's connection and queue when the stage fires.

Passing an unregistered lambda, closure, bound method, or unregistered job raises `QueueError("... callback ... is not registered ...")` at dispatch time, before anything is pushed. Each stage is *claimed* by exactly one worker: repositories claim transitions atomically (`UPDATE ... WHERE finished_at IS NULL` in SQL, `HSETNX` in a Lua script on Redis) and return them as `BatchOutcome(batch, first_failure, finished_now)`. `catch` fires on the first failure; `then` fires once all jobs finished with no failures and the batch was not cancelled; `finally` fires once all jobs finished. Custom repositories implement `create(name=, total_jobs=, options=, batch_id=)`, `find`, `record_success`/`record_failure` (returning `BatchOutcome | None`), `cancel`, `delete`; verify them with `karu.testing.contracts.contract_batch_repository(store_a, store_b)`. `RedisBatchStore` expires finished batches after `finished_ttl` (7 days).

**Delivery guarantees.** Jobs are at-least-once (a job whose worker dies is re-run after `retry_after`). Batch/chain callbacks are *at-most-once* (same as Laravel, which runs them inline in the worker): the transition is claimed atomically so no two workers run a callback, but the claim is recorded before the callback runs, so if the claiming worker is killed (`kill -9`, OOM) mid-callback the surviving workers do not re-run `then`/`catch`/`finally`. Make callbacks idempotent and keep them short; for must-run follow-up work have the callback dispatch a job (jobs are retried) rather than doing the work inline. Callback errors are logged through the app error reporter (an error log line with `phase=queue.callback.failed`) and never kill the worker.

Worker resilience: once a job is acknowledged (or failed), post-processing — unique-lock release, chain advance, batch counters and callbacks, lifecycle events — is contained. Transient errors (for example SQLite `database is locked`) are retried up to three times, then reported as `queue.job.bookkeeping_failed`; the worker keeps running. If processing crashes before the job is settled (for example a `JobProcessing` listener raises), the error is reported as `queue.worker.job_crashed` and the job is released for retry, or failed once its tries are used up.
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

### Running workers and process signals

`queue:work`, `schedule:work` and `serve` stop gracefully on `SIGTERM` or `SIGINT` (Ctrl+C): the in-flight job/task/request finishes, ticks stop, `on_shutdown` hooks run and the process exits **0** — the same for all three, so a supervisor can treat any non-zero status as a failure (`serve` used to exit `-15` because uvicorn re-raised the signal). Exit codes: `0` success or graceful stop; `1` command error, bad usage or failed boot; `130` Ctrl+C before the app finished starting.

**App commands run through your app's entrypoint.** `queue:work`, `schedule:work`, `serve` and `migrate` need your `App`, so they run through the file that calls `karu.run(options)` (the starter's `main.py`). The `karu` console script has only standalone commands (`list`, `info`, `key:generate`, `new`, ...); run inside a project, it hands any other command to that entry file, `./main.py` or the file named by `$KARU_APP`, by `exec`ing `python main.py <args>` (like `php artisan`). So `exec .venv/bin/karu queue:work` also works, and the signal still reaches the worker because the `karu` process is replaced. Outside a project it reports `No such command`.

```bash
# supervisor / shell script: `exec` replaces the shell so the PID is the worker's
exec .venv/bin/python main.py queue:work --queue=default

# from a test or script that must signal it later
.venv/bin/python main.py queue:work & WORKER=$!   # NOT `uv run python main.py ...`
kill -TERM "$WORKER"; wait "$WORKER"              # exit status 0 after a graceful drain
```

Make sure the signal reaches the Python process itself, not a wrapper: `uv run python main.py queue:work` leaves `uv` as the parent and `kill $!` signals `uv`, which is what made workers look like they ignore SIGTERM. In Python test helpers use `subprocess.Popen([<venv>/bin/python, "main.py", "queue:work", ...])` and `proc.terminate()`; with `uv run` use `uv run --no-sync` plus `exec`, or signal the process group.

Scheduler commands:

- `schedule:list` — list all registered tasks.
- `schedule:run` — run all due tasks once.
- `schedule:work [--interval=<sec>]` — run the scheduler loop until stopped.

## Console (`karu.console`)

Commands implement the `Command` protocol (`name: str`, `description: str`, `async def handle(self, c: ConsoleContext) -> int`). `ConsoleContext` includes injectable prompt helpers (`ask()`, `confirm()`, `confirm_to_proceed()`, `search()`) and Rich output helpers (`echo()`, `info()`, `warning()`, `error()`, `table()`).

- **Non-interactive input.** When stdin is closed or not a TTY (cron, CI, `docker exec` without `-t`, `</dev/null`), `ask()`/`confirm()` return their default instead of raising `EOFError`; `confirm_to_proceed()` then prints `Command cancelled: no interactive input. Re-run with --force.` and returns `False` (built-ins exit 1).
- **Markup.** `info()`/`warning()`/`error()` print the message as plain text, so user data containing `[...]` is never interpreted; pass `markup=True` to use Rich markup. Lines are never soft-wrapped, so long paths stay copyable. `table()` renders `str` cells as plain text too (`markup=True` interprets them); pass `rich.text.Text` (e.g. `Text("UP", style="green")`) or any Rich renderable for styled cells.
- **Option validation.** Before `handle()` runs, options are checked against `accepted_options` (names without dashes) when the command declares it, else against every `--flag`/`-f` spelled in `usage`. An unknown option fails with exit 1 and a did-you-mean hint (`The "--prot" option does not exist for "serve". Did you mean "--port"?`). Commands with neither attribute accept anything; set `accepted_options = None` to opt out. `--force`, `--isolated`, `--show` and `--help` are always accepted. Unknown commands suggest close matches; `migrate:rollback` explains that migrations are forward-only. Public flag helpers for your own commands: `from karu.console import flag_value, has_flag, positional_args` — `flag_value(c.args, "--name", default=None)` reads `--name=val` or `--name val`, `has_flag(c.args, "--force")` tests for a bare flag, and `positional_args(c.args, value_flags=("--name",))` returns the non-flag arguments. `c.options` also holds your command's own flags, parsed by `parse_options(c.args)`: `--sync` → `True` and `--limit=5` → `"5"` (a space-separated value such as `--limit 5` is left for `flag_value`). The framework keys `show` and `isolated` are always present; `c.args` is unchanged. `Console` supports `--isolated` / `--isolated=<exit_code>` (backed by the app cache lock; import and implement `from karu.console.command import Isolation` to customize lock name and expiry).

Standalone `karu` CLI commands (no `App` required): `help [command]`, `list`, `info`, `key:generate [--show] [--env-file=<path>]`, `new <name> [--dir=<path>] [--force] [--api | --ssr] [--db=sqlite|postgres] [--redis] [--karu-source=...]` (see [Frontend and Inertia](frontend-and-inertia.md#scaffolding-new-apps-karu-new)).

`app.commands` holds only explicitly registered commands; `Console(app=app, commands=app.commands)` merges `default_commands()`: `route:list [--json] [-v]` (`-v` lists middleware names; `--json` rows include `middleware_names`), `serve [--host=<host>] [--port=<port>]` (defaults: `SERVER_HOST`/`SERVER_PORT`), `vendor:publish`, `event:list`, `queue:*`, `make:job`, `schedule:*`, `cache:clear`, `cache:prune`, the `make:*` generators below, and (when the DB extra / `sqlalchemy` is installed) `migrate`, `migrate:fresh`, `migrate:status`, `schema:dump`, `db:seed [--seeder=<name>] [--mute-events] [--force]` (`--class` is an alias of `--seeder`).

### Generators (`make:*`)

Generators write into the app root (`--dir=<path>` overrides the directory), print app-relative paths, create missing package `__init__.py` files and refuse to overwrite an existing file without `--force`. Every stub passes the scaffold's ruff and ty configuration.

| Command | Writes |
| --- | --- |
| `make:model <Name> [-m\|--migration] [-f\|--factory] [--table=<name>]` | `app/models/<snake>.py` (`@model.dataclass` with `id`/`name`/timestamps); `-m` adds a `create_<table>` migration, `-f` an `app/factories/<snake>_factory.py` `Factory` |
| `make:migration <name>` | `app/migrations/m<ts>_<name>.py`; `create_<table>` writes `schema.create(...)`, `add_<col>_to_<table>` writes `schema.alter(...)`. Timestamps always increase (two migrations in the same second keep creation order), duplicate names are rejected, and the migration is appended to `MIGRATIONS` in `app/migrations/__init__.py` |
| `make:handler <Name>` | `app/handlers/<snake>.py` with `index`/`show` handlers |
| `make:test <Name>` | `tests/test_<snake>.py` using `TestClient(create_options())` |
| `make:listener <Name> [--event=<Event>]` | `app/listeners/<snake>.py` async listener function |
| `make:command <Name> [--command=<app:name>]` | `app/commands/<snake>.py` console command class (register via `Options(commands=...)`) |
| `make:seeder <Name>` | `app/seeders/<snake>.py` `seeder(...)` (register via `Options(seeders=...)`) |
| `make:job <Name>` | `app/jobs/<snake>.py` queue job (see Queues above) |
