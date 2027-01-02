# Async and Operations

## Events (`karu.event`)

Register listeners on `Options(listeners=[...])` or `registrar.listen(EventType, handler, after_commit=None, name=None, queued=False, queue=None, connection=None, tries=None, backoff=None, timeout=None)`.

Queued listeners run on a queue worker instead of inline:

```python
def register(r: Registrar) -> None:
    r.listen(OrderShipped, send_receipt, queued=True, connection="redis", queue="mail")
    r.listen(WebhookDue, deliver_webhook, queued=True, tries=8, backoff=(5, 30, 300), timeout=20)
```

- `queued=True` pushes an allowlisted JSON job (`karu.event.queued_listener`) carrying the event payload; the listener runs on whichever worker pops it. `connection=` / `queue=` choose where it is pushed (default: the default connection and the job's default queue), so workers on a non-default connection pick it up.
- `tries` / `backoff` / `timeout` set the queued job's retry policy; unset, the job defaults apply (`3`, `(1, 5, 30)`, `QUEUE_TIMEOUT`). Use a `JobFailed` listener for "give up" handling.
- The event is serialized as JSON: `to_payload()` if defined, else dataclass fields, Pydantic `model_dump(mode="json", round_trip=True)`, a mapping, or public `__dict__` attributes. On the worker it is rebuilt with `from_payload()`, `model_validate()`, or the dataclass constructor (each value is converted to its field's annotated type; see "Arguments" under Queues).
- A listener registered for a base class gets the subclass that was dispatched, so the worker must have imported that subclass.
- `after_commit` defaults to `True` for queued listeners and `False` otherwise (`registrar.listen` only; a raw `ListenerRegistration` keeps its own `after_commit=False` default).
- In `Options(listeners=[...])` use 2/3-tuples `(Event, handler[, after_commit])` for inline listeners or `ListenerRegistration(Event, handler, queued=True, queue=..., connection=..., name=...)` for queued ones; `Dispatcher.listen_queued(..., connection=...)` is the runtime equivalent.
- Boot fails fast (`StartupError`) when a queued listener names an unknown queue connection, when `queue=`/`connection=`/`tries=`/`backoff=`/`timeout=` is passed without `queued=True`, or when `tries < 1` / `timeout <= 0`.
- Testing: under `client.fake_queue()` a queued listener is recorded as a `QueuedEventJob` (exported from `karu.event`). Assert it with `queue.assert_listener_queued(send_receipt)` (or the listener `name=`), optionally with a predicate that receives the original event: `queue.assert_listener_queued(send_receipt, lambda e: e.order_id == 7)`; also `assert_listener_not_queued(...)` and `queued_listeners(listener=None)`. `client.fake_events()` instead records the event itself without running any listener.

Exports in `karu.event`:

- `QueuedEventJob` (the allowlisted wrapper job: `listener_name`, `event_data`, plus `listener` / `event` on the dispatching side).
- `Dispatcher`, `Listener` (`TypeAliasType` for `Callable[[Any], Awaitable[Any] | Any]`; use `ListenerRegistration` for listener registration metadata/records), `ListenerRegistration`, `InterceptorFn`, `QueueDispatchFn`.
- `dispatch`, `has_listeners`, `muted`.

Inspect registered listeners with the `event:list` console command.

**Model lifecycle events.** `karu.orm` models send `Creating`/`Created`, `Updating`/`Updated`, `Saving`/`Saved`, `Deleting`/`Deleted` and `Restoring`/`Restored` through `app.events` (inside a scope) when their session sends its changes. These are generic classes with a `model` field, so a listener on `Created` receives every model's creations — filter on the type:

```python
from karu.orm import Created


async def audit_account_created(event: Created) -> None:
    if not isinstance(event.model, Account):
        return
    ...


r.listen(Created, audit_account_created)
```

For logic that belongs to one model, define hook methods on the model instead (sync or async, no arguments): `before_create`/`after_create`, `before_update`/`after_update`, `before_save`/`after_save`, `before_delete`/`after_delete`, `before_restore`/`after_restore`. Bulk statements (`session.execute(update(Post)...)`, `db.table(...).insert/update/delete`) fire **no** model events or hooks. `orm.muted(Account)` suppresses both for the block.

## Tasks and Ticks (`karu.task`)

Structured concurrency helpers built on `asyncio.TaskGroup`:

- Helpers: `Group`, `TaskFn`, `both`, `each`, `first`, `go`, `map`, `run`, `sleep`, `timeout`. `both`, `map`, `first` and `timeout` are overloaded for sync and async callables, so `total, items = await task.both(count, fetch)` types each element as the awaited result (no `cast` needed).
- Periodic background loops: `Tick` and `TickRunner` (register on `Options(ticks=[...])` or `registrar.ticks(...)`, managed via `app.start_ticks()` / `await app.stop_ticks()`). `Tick(name, interval, fn, run_on_start=False, processes=None)`: set `run_on_start=True` to run immediately when the loop starts instead of after one interval. Ticks start in `serve`, `queue:work`, `schedule:work` and commands with `with_ticks = True` — not in one-off commands or tests (use `await client.tick(name)`). Ticks are per-process heartbeats (cache warmers, gauges): by default every such process runs every tick, so 3 workers + 2 web processes run it 5 times. Place a tick with `processes=("schedule",)` / `("serve", "queue")` (kinds: `serve`, `queue`, `schedule`, or a custom command's `tick_process`/name); `app.start_ticks("queue")` starts only the ticks placed there (`None` starts all). For work that must run once per interval across the whole fleet, use the scheduler with `on_one_server()`.

## Lottery & Inspiring (`karu.lottery`, `karu.inspiring`)

- `karu.lottery`: `Lottery`, `odds`, `always_win`, `always_lose`, `fix` (deterministic test control via `TestClient.lottery(sequence)`).
- `karu.inspiring`: `QUOTES`, `quote()`, `quotes()`.

## Cache (`karu.cache`)

Read-through caching is a one-liner via `stats = await request.app.cache.remember("dashboard:stats", 300, compute_stats)`. Supported `CACHE_DRIVER` values are `memory` (default), `database`, `file`, `failover` (uses Redis as primary when configured, requiring `karu[redis]`, else `FileStore`), `discard`, and `redis` (requires `karu[redis]`). For the full `app.cache` repository API (`remember`, `flexible`, `memo`, stores, and failover details), see [Cache & Redis](validation-and-security.md#cache-karucache--redis-karuredis). For `CACHE_DRIVER=database`, Karu does not auto-provision tables or ship a `cache:table` command — register `cache_migration()` (from `karu.cache`) or call `create_cache_tables(s)` in a migration:

```python
from karu.cache import create_cache_tables
from karu.schema import Schema


async def up(s: Schema) -> None:
    await create_cache_tables(s)
```

**Locks.** `app.cache.lock(name, seconds=10)` is held by one caller at a time, across processes with a shared cache store. `async with` doesn't wait: it raises `LockTimeoutError` when the lock is taken. To wait for it, call `block(timeout)`, and release it yourself:

```python
lock = app.cache.lock(f"invoice:{invoice_id}", seconds=30)
await lock.block(5)  # LockTimeoutError after 5 seconds
try:
    await send_invoice(invoice_id)
finally:
    await lock.release()
```

`seconds` frees the lock of a process that died, so make it longer than the work takes.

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

Dispatch jobs via `await karu.queue.dispatch(SendWelcomeEmail(user.id))` (or `await karu.queue.dispatch_sync(...)`) inside any active app/request scope, or directly on `app.queue`.

**Arguments.** A job's arguments are stored as JSON and converted back to the types its parameters declare: `datetime`, `date`, `UUID`, `Decimal`, enums, `Path`, dataclasses, Pydantic models, and lists or dicts of these. Dispatching a job with an argument that is missing, unknown or can't be converted to its declared type raises `TypeError`. A queued event's fields aren't checked. A parameter without an annotation arrives as plain JSON. The declared type decides: a value of a subclass comes back as the declared class, without the subclass's own fields. Database models arrive as dicts, because their hidden columns aren't stored; pass the ID and load the model in the job instead. For a union of similar classes, use Pydantic models with a discriminator field.

**Default queue and timeout.** Without `queue=` or `timeout=`, a job uses `QUEUE_DEFAULT` and `QUEUE_TIMEOUT`. `queue:work` without `--queue` also works on `QUEUE_DEFAULT`.

**Option precedence.** An argument passed to `@job(...)` always wins over a class attribute, including one inherited from a base class; an omitted argument keeps the class attribute (`queue = "polls"`, `tries = 5`, ...), else the default. Fields of a `@dataclass(slots=True)` job are per-instance and are read at dispatch time.

**Permanent errors.** Another try doesn't help when the other side refuses for good. Name such errors in `dont_retry`, an exception class or a tuple of them, and the job fails at once, without its remaining tries. Subclasses count too.

```python
from karu.httpclient import BlockedAddressError


@job(tries=8, dont_retry=BlockedAddressError)
async def deliver_webhook(url: str) -> None: ...
```

**Job middleware.** Declare middleware with `@job(middleware=(RateLimited(lambda job, envelope: "api", max_attempts=60),))` or a method that is called each time the job runs (so it can read settings or job state):

```python
@job(queue="polls")
class PollFeed:
    def __init__(self, host: str) -> None:
        self.host = host

    def middleware(self) -> list[Any]:
        settings = karu.services_of(Settings)
        return [
            RateLimited(lambda job, _: f"host:{job.host}", max_attempts=settings.per_host_limit)
        ]

    async def handle(self) -> None: ...
```

Decorator middleware runs first, then the method's. A `middleware` attribute that is neither a list/tuple nor a method raises `TypeError` at decoration.

**Unique jobs.** `unique=True` derives the lock key from the job name and payload. Define `unique_id()` (method) or a `unique_id` string attribute to choose the key yourself, e.g. `def unique_id(self) -> str: return f"poll:{self.source_id}"`; the lock lasts `unique_for` seconds or until the job finishes. Two kinds of job may use the same ID.

If a chain reaches a unique job that is already queued, the chain stops there: the worker logs `queue.chain.stopped` and runs the chain's catch callbacks. Jobs in a batch ignore `unique`.

**Debounced jobs.** A unique job keeps the first dispatch; a debounced job keeps the latest one. Use it for work like updating a search index after the last of several edits:

```python
@job(debounce_for=30, max_wait=120)
class ReindexPost:
    def __init__(self, post_id: int) -> None:
        self.post_id = post_id

    def debounce_id(self) -> str:
        return str(self.post_id)

    async def handle(self) -> None: ...
```

- Each dispatch waits `debounce_for` seconds (or the dispatch's own `delay`, if that is longer). When its turn comes, the worker drops it if a newer dispatch with the same `debounce_id()` was made. Without a `debounce_id`, all dispatches of that job type are one group.
- `max_wait` limits the total wait while dispatches keep coming, counted from the oldest one still waiting. The first dispatch after that limit always runs, even if newer ones arrive before a busy worker gets to it. `max_wait` never shortens a dispatch's own longer `delay`.
- Debouncing saves work; it does not guarantee a single run. If the cache is unreachable, or a process stops in the middle of a dispatch, a replaced job may still run.
- A retry of a failed job is dropped too once a newer dispatch exists. `queue:retry` always runs the job.
- The state lives in the cache. As with unique jobs, a shared queue (`database`, `redis`) needs a shared cache store; Karu refuses `CACHE_DRIVER=memory` at startup. `CACHE_DRIVER=discard` is refused too, because it stores nothing.
- Jobs in a chain or batch, on the `sync` queue, or sent with `dispatch_sync` are never delayed or dropped.
- A job can't be both `unique` and debounced.

**Releases vs. tries.** A job released by middleware (`RateLimited`, `WithoutOverlapping`) or by raising `JobReleasedError(delay=...)` is put back on the queue without using up a try: only exceptions count against `tries`. (Releases never count, so a job that is always released is retried forever.) The `sync` queue has nowhere to put a released job, so it logs `queue.job.release_dropped` and doesn't run the job again.

**New jobs during a deploy.** A worker that still runs the old code may take a job, or an event for a queued listener, that only the new code knows. It logs `queue.job.unknown` once and puts the job back every 30 seconds, without using up a try, so that a restarted worker runs it. If no worker knows it for 10 minutes, it goes to the failed jobs, and `queue:retry` runs it once the workers have the code.

**Failure handling.** There is no per-job `failed()` method; listen for `JobFailed` (`envelope`, `err`, `duration_ms`) — `r.listen(JobFailed, on_job_failed)` — and branch on `event.envelope.job_name`. Failed jobs are listed by `queue:failed`, and `queue:show <uuid>` prints one with its arguments, attempts, job ID, request ID and traceback. Both leave out the secrets that the log leaves out (see `log_secret_keys`), and the arguments of Karu's own jobs, such as a queued mail. Every line that is logged while a job runs has its `job`, `job_id` and, if a request led to the job, that `request_id`. In code, `app.queue.failed_jobs(limit=50)` returns them as `FailedJob` records, the newest first, and `find_failed()`, `retry_failed()` and `forget_failed()` take the `uuid` of one. A `FailedJob` has everything that was stored; call its `without_secrets(app.options.log_secret_keys)` before you show it to someone. Pass `connection=` for another than the default.

Inside `handle()`, access the active app with `from karu import current_app, require_app` (also re-exported from `karu.queue`). In handlers, jobs and commands use `require_app()` — it returns a non-optional `App` (and raises `ScopeError` outside a `UnitScope`), so no narrowing is needed; `current_app()` returns `App | None` for code that may run outside a scope.

Drivers exported by `karu.queue`:

- `SyncDriver` (default; `QUEUE_DRIVER=sync`)
- `MemoryDriver`
- `DatabaseDriver` (with `create_queue_tables`, `queue_migration`, `DatabaseBatchStore`) — register `queue_migration()` (from `karu.queue`) or call `await create_queue_tables(schema)` in a migration to create the `jobs`, `failed_jobs`, and `job_batches` tables. An app that made them with Karu 0.0.9 or older needs a new migration that calls `create_queue_tables(schema)` again, with the same table names: it keeps the jobs, and replaces an index that let a long queue slow down. Workers, and code that queues jobs, wait while it builds the indexes, usually less than a second. `migrate:check` tells you if it is missing. Setting `QUEUE_DRIVER=database` registers `DatabaseDriver` when no custom `"database"` driver is pre-registered in `options.queue_connections` (preserving any supplied driver) and always attaches `DatabaseBatchStore`.
- `RedisDriver` (requires `karu[redis]`). Keys are prefixed with `QUEUE_PREFIX` (default `karu_q:`, validated at boot: 1-64 chars of letters, digits and `_ - . : { }`) so several apps can share one Redis. `QUEUE_DRIVER=redis` also attaches `RedisBatchStore` (same client and prefix), so batches work on Redis. Extra Redis connections are declared by Redis connection *name*: `r.queue_connection("audit", driver="redis", redis="default", prefix="audit_q:")` (also `retry_after=`; or `Options(queue_connections={"audit": RedisQueueConnection(redis="default", prefix=...)})`). They use the app's bounded pool (`REDIS_MAX_CONNECTIONS`), are validated at boot, and close with the App; `prefix` defaults to `QUEUE_PREFIX`. Passing a ready `Driver` instance still works.
- `DiscardDriver`

`QueueManager` (`app.queue`) supports:

- Single & bulk dispatch: `dispatch`, `dispatch_sync`, `bulk`, `push_raw_envelope`.
- What waits: `pending_count(queue)`, `counts()`, which returns the `QueueCounts` (`waiting`, `delayed`, `running`) of each queue that has jobs, and `waiting_since()`, which returns since when each queue has had a job that no worker took, for example `{"mail": datetime(...)}`. A time long ago means that `queue:work` doesn't run for that queue or can't keep up. Jobs delayed until later, and queues where nothing waits, are left out.
- Chains: `chain(jobs, queue=..., connection=..., catch_fn=...)` / `dispatch_chain(...)` (`Chain`; `.catch(*callbacks)` appends).
- Batch lookup: `await app.queue.batches.find(batch_id)` returns the `Batch` (or `None`) with `total_jobs`, `pending_jobs`, `failed_jobs`, `progress()`, `finished()`, `cancelled()`; `await app.queue.batches.cancel(batch_id)` cancels it.
- The `sync` queue runs each job of a `bulk` or batch, then raises the first error. A batch with `allow_failures=True` doesn't raise.
- A failing job on the `sync` queue raises to the code that dispatched it. After a commit (an after-commit listener or job, or `tx.after_commit`), the data is saved already, so the failure goes to the app's error reporter instead (`phase=queue.job.failed`) and the next jobs still run. `sync` doesn't keep failed jobs or retry them; use `database` or `redis` for that.
- Batches: `batch(jobs, name="", allow_failures=False, ...)` / `dispatch_batch(..., then_fn=..., catch_fn=..., finally_fn=..., after_commit=None)` (`Batch`, `BatchOutcome`, `PendingBatch`, `BatchRepository`, `MemoryBatchStore`, `DatabaseBatchStore`, `RedisBatchStore`). `PendingBatch.then/catch/finally_(*callbacks)` append.

Batch and chain callbacks work across processes (the web process can dispatch, any `queue:work` process settles). They are stored as JSON with the batch record (in `job_batches.options` / the Redis batch hash) or in the chain's job envelope, and resolved only through the startup job allowlist — never pickled, never imported dynamically. A callback must be either:

- a **registered function**, listed in `Options(jobs=[...])` / `registrar.jobs(...)` (a function decorated with `@job(name=...)` works too) or registered with `app.queue.register_callback(fn, name=...)`. It runs inline on the worker that settles the batch/chain: `then(batch)`, `finally_(batch)`, `catch(batch)` or `catch(batch, err)` (the real exception), chain `catch(envelope, err)`. Errors are reported through the app's error reporter and not retried; or
- an **instance of a registered job class**, which is dispatched as a normal queued job (with retries) on the batch's/chain's connection and queue when the stage fires.

Passing an unregistered lambda, closure, bound method, or unregistered job raises `QueueError("... callback ... is not registered ...")` at dispatch time, before anything is pushed. Each stage is *claimed* by exactly one worker: repositories claim transitions atomically (`UPDATE ... WHERE finished_at IS NULL` in SQL, `HSETNX` in a Lua script on Redis) and return them as `BatchOutcome(batch, first_failure, finished_now)`. `catch` fires on the first failure; `then` fires once all jobs finished with no failures and the batch was not cancelled; `finally` fires once all jobs finished. Custom repositories implement `create(name=, total_jobs=, options=, batch_id=)`, `find`, `record_success`/`record_failure` (returning `BatchOutcome | None`), `cancel`, `delete`; verify them with `karu.testing.contracts.contract_batch_repository(store_a, store_b)`. `RedisBatchStore` expires finished batches after `finished_ttl` (7 days).

**Delivery guarantees.** Jobs are at-least-once (a job whose worker dies is re-run after `QUEUE_RETRY_AFTER`). Batch/chain callbacks are *at-most-once*: the transition is claimed atomically so no two workers run a callback, but the claim is recorded before the callback runs, so if the claiming worker is killed (`kill -9`, OOM) mid-callback the surviving workers do not re-run `then`/`catch`/`finally`. Make callbacks idempotent and keep them short; for must-run follow-up work have the callback dispatch a job (jobs are retried) rather than doing the work inline. Callback errors are logged through the app error reporter (an error log line with `phase=queue.callback.failed`) and never kill the worker.

**Long jobs and dead workers.** A worker reserves a job for `QUEUE_RETRY_AFTER` seconds and renews that while the job runs, so a job may take longer than that. Renewing needs the event loop: an `async` job that blocks it can lose its reservation, and then a second worker runs the job too or, after the last try, records it as failed. In that case only the worker that holds the reservation settles the job's chain, batch and unique lock; the other logs `queue.job.reservation_lapsed`. If the queue can't be reached when a job ends, the worker keeps trying to report it until its reservation lapses (`queue.job.settle_retrying`), so that a short outage doesn't run a finished job again. A longer outage, or a worker that is stopped during it, can still run it twice. A worker that dies has used up one of the job's `tries`, so a job that kills its workers ends up in the failed jobs. The other jobs that ran in that process lose a try too. Give jobs that may use up the memory or crash a native library a queue and a `queue:work` process of their own, with `--concurrency=1`. When a stopping worker runs out of `--shutdown-timeout`, it puts its unfinished jobs back on the queue without using up a try. A sync job then waits `QUEUE_RETRY_AFTER` first, because its thread may still be running.

**Sync jobs** run in a thread of their own. Python can't stop a thread, so after a timeout the job counts as failed while its thread runs on. Its next try waits at least `QUEUE_RETRY_AFTER`.

**Custom drivers.** `ack()` and `release()` return `False` when the reservation has lapsed, and `fail()` returns an empty string. A driver whose `push()` runs the job itself sets `runs_inline = True`. Add `retry_after` and `renew(receipt_id)` (the `Renewer` protocol) to have reservations renewed. Add `counts()` for `queue:status` and `karu_queue_depth`, and `waiting_since()` to tell how long the oldest job has waited. Check a driver with `contract_queue_driver` from `karu.testing.contracts`, and one that has `waiting_since()` also with `contract_lapsed_jobs`, given a `retry_after` below a second.

Worker resilience: when the queue can't be reached, `queue:work` reports `queue.worker.poll_failed` and tries again, waiting up to 30 seconds between tries. It still exits with an error if the first poll fails, or with `--once` or `--stop-when-empty`. Once a job is acknowledged (or failed), post-processing — unique-lock release, chain advance, batch counters and callbacks, lifecycle events — is contained. Transient errors (for example SQLite `database is locked`) are retried up to three times, then reported as `queue.job.bookkeeping_failed`; the worker keeps running. If processing crashes before the job is settled (for example a `JobProcessing` listener raises), the error is reported as `queue.worker.job_crashed` and the job is released for retry, or failed once its tries are used up.
- Unique jobs & middleware: `DEFAULT_UNIQUE_FOR_SECONDS`, `validate_unique_for`, `WithoutOverlapping`, `RateLimited`, `JobMiddleware`. Note that `unique=True` with shared queue drivers (`database`, `redis`) requires a shared cache store (such as Redis) to enforce uniqueness across workers.
- Lifecycle events & errors: `JobProcessing`, `JobProcessed`, `JobFailed`, `JobReleasedError`, `JobTimeoutError`, `QueueError`, `UnknownJobError`.
- Worker: `Worker(manager, queues=("default",), connection=None, concurrency=1, ..., log_jobs=True)` (`run()`, `stop()`, `stop_event`).

**How many at once.** `--concurrency` helps jobs that wait for something, such as an API. On SQLite, which allows one writer at a time, short jobs get slower with more: use one process with `--concurrency=1`, and PostgreSQL or Redis for more. An idle worker looks for new jobs every half second. `--sleep=3` makes that rarer, which saves queries but starts the first job after a pause up to 3 seconds later.

**Worker logs.** Each job processed by `queue:work` logs `queue.job.processing` and `queue.job.processed` at **info** on the app logger (fields `job`, `job_id`, `queue`, `attempt`, `max_tries`, and `duration_ms` on `processed`); `queue.job.retrying` / `queue.job.failed` are warnings (with `error` and `duration_ms`) and `queue.job.released` is debug. `queue:work --quiet` (or `Worker(log_jobs=False)`) drops the two info lines; `LOG_LEVEL=warning` hides them too.

Queue console commands:

| Command | Flags / Args | Purpose |
| --- | --- | --- |
| `queue:work` | `[--once] [--stop-when-empty] [--queue=<name>[,<name>...]] [--connection=<name>] [--max-jobs=<n>] [--concurrency=<n>] [--sleep=<sec>] [--shutdown-timeout=<sec>] [--quiet]` | Process jobs from the queue; `--queue=high,default,low` is a priority list (earlier queues are drained first) |
| `queue:status` | `[--connection=<name>] [--json]` | Show for each queue how many jobs wait, are delayed and run, how long the oldest has waited, and how many jobs failed. Exits with 1 if a connection doesn't answer (in `problems` with `--json`) |
| `queue:failed` | `[--connection=<name>] [--limit=50] [--json]` | List the newest failed queue jobs, or all of them with `--json` and no limit (UUID, job, connection, queue, exception summary, timestamp) |
| `queue:show` | `<uuid> [--connection=<name>]` | Show a failed job and its whole traceback |
| `queue:retry` | `<uuid\|all> [--connection=<name>]` | Retry a failed job or all failed jobs. The retried job no longer counts towards its batch. A second retry at the same moment is refused, which works across processes only with a shared cache such as Redis. A job that can't be read can't be retried. `all` goes on past a unique job that is already queued, and then exits 1 |
| `queue:forget` | `<uuid> [--connection=<name>]` | Delete a failed job record |
| `queue:flush` | `[--connection=<name>]` | Flush all failed queue jobs |
| `queue:clear` | `[--queue=<name>] [--connection=<name>]` | Delete the jobs of a queue, except those a worker is running |
| `make:job` | `<ClassName> [--dir=<path>]` | Scaffold a JSON-serializable job class |

## Durable Workflows (`karu.workflow`)

> For the complete tutorial, determinism rules, compensation patterns, typed inboxes, signed email resume links, and testing, see the dedicated [Durable Workflows](workflows.md) guide.

Build deterministic, replayable multi-step workflows backed by `karu.queue` workers and `DatabaseWorkflowStore` (the default; add `workflows_migration()` to `Options(migrations=...)`, or call `create_workflow_tables(schema)` in a migration of your own). `MemoryWorkflowStore` loses every run when the process exits and is not shared between processes, so it is only the default in tests (`read_testing_env()`); select it with `WORKFLOW_STORE=memory`:

```python
from datetime import timedelta
from typing import Any

from karu.workflow import Workflow, WorkflowContext


class OrderWorkflow(Workflow):
    name = "orders.fulfill"

    async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        trace_id = await ctx.uuid()
        receipt = await ctx.step("charge", lambda: {"amount": payload["amount"]})
        await ctx.sleep(timedelta(minutes=5))
        approval = await ctx.wait_for_signal("approved", timeout=timedelta(hours=1))
        return {"trace_id": trace_id, "receipt": receipt, "approval": approval}
```

- Register workflows via `Options(workflows=[OrderWorkflow], workflow_store=...)` or `registrar.workflow(OrderWorkflow)`. Runs go to the queue in the class's `queue`, or else in `WORKFLOW_QUEUE`, or else in `QUEUE_DEFAULT`.
- `WorkflowContext` primitives: `await ctx.step(name, fn, tries=1, backoff=None, timeout=3600)` (saves the result and replays it as JSON on later turns, with optional retries/backoff/timeout), `ctx.fatal(message)` / `karu.workflow.fatal(message)` (aborts the step without trying again), `await ctx.parallel(*branches, key=None)` (concurrent leaf branches cached per branch for deterministic replay), `ctx.inbox(signal_name, schema=...)` (`Inbox[T]` typed channel with `receive()` and `drain()`), `await ctx.claim_token(signal_name, ttl=...)` (HMAC-SHA256 signed resume token verified via `verify_claim_token()` / `resume_with_token()`), `await ctx.sleep(duration)` (suspends and schedules a delayed `RunWorkflowJob`), `await ctx.wait_for_signal(name, timeout=...)` (suspends until `karu.workflow.signal(...)` or raises `WorkflowTimeoutError`), `await ctx.child(ChildWorkflow, payload)` (durable child workflow with automatic parent wakeup), and deterministic `await ctx.now()` / `await ctx.uuid()`.
- **Give each step its own name.** A result is saved under its step's name, so using a name twice in one run fails the run; in a loop, include the index (`f"remind:{day}"`). The same goes for an explicit `key=` on `sleep`, `wait_for_signal`, `receive`, `drain`, `claim_token`, `resume_url`, `child`, `now` and `uuid`. A step that raised `StepFailedError` may be tried again under the same name. To limit how long a step takes, pass it `timeout=` (an hour by default, and always for a branch). It can't stop a sync function, which blocks the worker, so make steps with I/O async. Code outside steps fails the run after an hour without a step. Don't use `asyncio.timeout()` around it: that leaves no trace in the history, so later turns would run the step again. A step cut off by such a timeout, or by a failure next to it in a `TaskGroup`, can only run again under another name. Names used inside another step or a `parallel` branch are separate: they only have to be unique there.
- **A failure is part of the history.** Once a step has failed all its `tries`, or called `fatal()`, it raises `StepFailedError` (with `step`, `error` and `fatal`), in this turn and in every later one, without running again. So a workflow that handles the failure takes the same path each time (see "Handling a failed step" below). Catch `StepFailedError`, not the exception that the step itself raised. A failed branch makes `parallel` raise it too, and a failed child workflow raises `WorkflowError`. `workflow:retry` on a failed run tries only the step, branch, child or timed-out wait that ended the run again; failures that the workflow handled stay as they were. If a handler raises an error of its own, raise it `from` the `StepFailedError` to have `workflow:retry` try that step again, and without it if the handler has already undone earlier steps. An invalid signal that failed `receive()` or `drain()` is dropped by `workflow:retry`, and another try of a step also tries the child workflow in it again. In a loop around `except StepFailedError`, give a `sleep` or `child` that runs only after a failure its own `key=`.
- **Backoff.** A wait of 5 seconds or more between tries frees the worker, and the queue wakes the run up again. Inside another step or a `parallel` branch, and with a queue driver that can't delay jobs, the worker waits instead. Failed tries are counted across turns and workers. A try that was cut off because its worker died is not counted: the step runs again.
- **Wait for one thing at a time.** A `sleep`, signal, child or long backoff stops the whole workflow. Next to other waits in `asyncio.gather()` or a `TaskGroup`, only one of them is listened to, so give flows that wait side by side a child workflow each. A step next to a wait that is about to start, or whose next try is due, still runs first. `parallel` refuses branches that wait.
- **Side by side, name everything.** Prefer `ctx.parallel` over `asyncio.gather()`. If flows do run side by side, pass an explicit `key=` to each `parallel`, `child`, `uuid`, `now`, `claim_token`, `resume_url`, `inbox().drain()`, and other operation in them. Don't hold an `asyncio.Lock` or `Semaphore` around a `ctx` call: a wait lets the steps next to it finish first, and they may need the lock. Take it inside the step's function. Automatic names are numbered in the order of the calls, and that order can change when the workflow is replayed. Two operations of one kind would then get each other's saved results.
- **Calls in another task need a key.** Calls to `parallel`, `child`, `uuid`, `now`, `claim_token`, `resume_url`, and `inbox().drain()` that the workflow or a step itself makes, one after another, need none: Karu numbers them. In any other task, give each call its own key, such as `ctx.parallel(*branches, key=order_id)` or `ctx.uuid(key="trace")`: once per run, or once per step if the call is inside one. Each flow in `asyncio.gather()`, `asyncio.create_task()` or a `TaskGroup` is such a task, even if only one of them makes the call, and so is the call in `asyncio.gather(ctx.parallel(...), ctx.step(...))` or `asyncio.gather(ctx.child(...), ctx.step(...))`. Naming the branches of `parallel` is not enough. A call without its key — or a `parallel` with a key that is taken — fails the run: steps already at work finish, and nothing else starts, even if the workflow catches the error. The number of a group without a key counts as taken too, so don't use plain numbers as `parallel` keys next to such calls.
- **Adding keys to a run that is under way.** A key gives the operation a new name. To keep what the run has saved, use its old key from `workflow:inspect`: `key="1"` continues `parallel:1`, `key="uuid:1"` continues `uuid:1`, `key="child:1"` continues `child:1`, and similarly for `now`, `claim_token`, `resume_url`, and `inbox().drain()`. Do that for **every** call of that kind in the same workflow or step, also for those that the workflow makes itself. Calls without a key are numbered from 1 again, so one of them could otherwise get the saved results of a flow that now has a key, and Karu can't notice that if the new key is not the old one. `workflow:inspect` shows the saved events and their results, so check there which flow each one belongs to: it can differ from run to run. Then run `workflow:retry` if the run has failed.
- **Database transactions.** Open a transaction inside a step, with no `ctx` call in it. A `ctx` call inside an open transaction is refused, because a rollback would also undo the history of the workflow.
- **Cancelling** lets the active step finish and starts nothing after it. The run can be retried once that step has finished. Its child workflows go on: cancel them separately.
- **Make steps safe to repeat.** If a worker dies after a step's work but before its result is saved, or the database stays unreachable at that moment, the step runs again. A result that the database refuses to save, while it saves other things, fails the run. Await slow I/O instead of blocking the event loop, so the worker can keep its hold on the run.
- **When a worker dies:** a worker holds a run for 60 seconds and renews that while it works. Once the hold expires, the run continues from its last completed step as soon as the queue redelivers the job (`QUEUE_RETRY_AFTER`). If the job is gone too, for example because the queue was cleared, `workflow:recover` queues every such run again, and `workflow:retry <run_id>` does it for one run. `workflow:retry` accepts any run that hasn't completed and that no live worker holds.
- **Deploying a new workflow.** Update the workers before the code that starts it: a worker that doesn't know a workflow fails its run. `workflow:retry` then starts it again.
- **When the queue is down,** `start()` and `signal()` still save the run or signal. They log the error, and `workflow:recover` queues the run later, so schedule it (see below).
- **Queue driver.** Sleeps and timeouts are delayed jobs, so use `QUEUE_DRIVER=database` or `redis`. The default `sync` driver can't delay a job: a run that sleeps there logs a warning and stays `waiting` until `workflow:recover` runs. In a test with `sync`, the database store and `refresh_database()`, start children one after another: they share one transaction.
- Module-level helpers (delegating to `app.workflows` via `current_unit()`): `start`, `signal`, `cancel`, `retry`, `status`, `list_runs`, `count_runs` (by `workflow_name=`, `status=` and `updated_since=`, in UTC if it has no zone), `runs` (returns `RunSummary` items filtered by `RunFilter`), `history` (returns `list[WorkflowEvent]` with `seq`, `run_id`, `kind`, `key`, `payload_json`, `decode_payload()`, and `created_at`), `verify_claim_token`, `resume_with_token`, `resume_with_link`, `resume_routes`, `fatal`.
- CLI commands: `workflow:list [--status=<status>] [--limit=50]`, `workflow:inspect <run_id>`, `workflow:cancel <run_id>`, `workflow:retry <run_id>`, `workflow:recover`, `workflow:prune [--hours=24]`.

**Handling a failed step.**

```python
try:
    paid = await ctx.step("charge", charge_card, tries=3, backoff=[10, 60])
except StepFailedError:
    paid = await ctx.step("invoice", send_invoice)
```

**Resume links.** `ctx.resume_url()` makes a signed link that sends a fixed value to a waiting run, such as the "Approve" button in an email:

```python
class ExpenseWorkflow(Workflow):
    name = "expenses.approve"

    async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        approve = await ctx.resume_url(
            "decision", "approved", label="Approve", ttl=timedelta(days=3)
        )
        reject = await ctx.resume_url("decision", "rejected", label="Reject", ttl=timedelta(days=3))
        await ctx.step("email", lambda: send_approval_email(payload, approve, reject))
        return await ctx.wait_for_signal("decision", timeout=timedelta(days=3))
```

Add the route the links point to, in the API or web group:

```python
from karu.workflow import resume_routes


def api_routes(r: Router) -> None:
    resume_routes(r)  # or resume_routes(r, path="/approvals")
```

- `GET` shows a page with one button, named by `label`, and changes nothing, because mail scanners and link previews open links on their own. Pressing the button sends a `POST`, which resumes the run and answers `202`.
- A bad or expired link gets `403`. A link to a run that has ended or doesn't exist gets `404`.
- Anyone with the link can use it, more than once while the run is active, and can read the value in it. The first answer to a wait counts; the page says so, but it does not say whether an earlier answer exists. Give each wait in a workflow its own signal name, so that a late click, or a claim token used twice, can't answer a later wait, and put sensitive decisions behind a page that needs a login.
- For a page of your own, name your route `workflow.resume` and call `karu.workflow.resume_with_link(request.query_params.get("token", ""))` from its `POST` handler. Don't add a `{token}` parameter to its path: Karu logs the path of a request, but not its query. It raises `InvalidClaimTokenError` or `WorkflowNotFoundError`.

**Events.** Each time a run ends, Karu dispatches `RunCompleted`, `RunFailed` (with `error`) or `RunCancelled` (with `reason`), each with `run_id`, `workflow_name`, and `duration_ms`. Listen with `r.listen(RunFailed, on_run_failed)`. An event is sent at most once: if the worker dies right after saving the result, it is lost.

**Upkeep.** Schedule both commands:

```python
def define_schedule(s: Schedule) -> None:
    s.command("workflow:recover").every_five_minutes()
    s.command("workflow:prune").daily()
```

`workflow:recover` queues runs again that are more than a minute overdue: pending ones, those whose timer is due or signal has arrived, those whose worker died, and parents whose child has finished. A wake-up too many is harmless, since one worker runs a workflow at a time and finished steps are not repeated. `workflow:prune` deletes runs that finished more than 24 hours ago (or `--hours`), with their history and signals. A child workflow is kept for as long as its parent.

## Scheduler (`karu.schedule`)

Install `karu[schedule]` for `croniter` support. Register schedules via `Options(schedule=fn)` or `registrar.schedule(fn)`:

```python
from karu.schedule import Schedule


def define_schedule(s: Schedule) -> None:
    s.command("cache:prune").hourly().on_one_server()
    s.job(DigestJob).daily_at("08:00").without_overlapping(expires_after=1800.0)
    s.call(cleanup).every_five_minutes().weekdays().between("09:00", "17:00")
```

`ScheduledTask` timing & guard methods: `timezone(tz)`, `cron(expr)`, `every_minute`, `every_five_minutes`, `every_ten_minutes`, `every_fifteen_minutes`, `every_thirty_minutes`, `hourly`, `hourly_at(minute)`, `daily`, `daily_at(time_str)`, `weekly`, `weekly_on(day, time_str="00:00")`, `monthly`, `weekdays`, `weekends`, `between(start, end)`, `when(pred)`, `skip(pred)`, `without_overlapping(expires_after=3600.0)`, `on_one_server()`, `name(label)`, `description(text)`. Inspect registered entries via `schedule.tasks`; each `ScheduledTask` exposes `target`, `expr`, and `description_text` (not `label` or `expression`).

Events: `ScheduledTaskStarting` (`task`, `started_at`), `ScheduledTaskFinished` (also `duration_ms`), `ScheduledTaskFailed` (also `error`), `ScheduledTaskSkipped` (`task`, `reason`). The events of one run have the same `started_at`, and `by_hand` is true in those of `run_task()`.

`s.call(fn, *args, **kwargs)` runs `fn(*args, **kwargs)` (sync or async) inside a fresh `app.scope()`, so `require_app()`, `karu.db.current()` and models work there. `s.job(JobClass)` dispatches a new job each run; `s.command(name, *args)` runs a console command (non-zero exit = failure).

`when(pred)` and `skip(pred)` take a sync or async function with no argument or with the current time. An error in one fails that task only; the other tasks still run.

**Overlapping runs.** `schedule:work` starts the due tasks of each minute on time, even while an earlier minute's tasks are still running. Within a minute, tasks run one after another. Add `without_overlapping()` to a task that must not run twice at once. Its lock expires after `expires_after` seconds (one hour by default), in case a process dies. If you run the scheduler on several servers, make that longer than the task ever takes. Sync functions run in a thread without an event loop, so use `async def` for a task that calls asyncio.

**Startup and logs.** `schedule:work` and `schedule:list` refuse to start when a `command()` or `job()` names something that doesn't exist, and `schedule:run` warns. `schedule:work` and `schedule:run` print a line per run, and log `schedule.task.starting`, `finished` and `skipped` at debug only; with `schedule:work --quiet`, or `run_due()` from your own code, they are logged at info.

**Task names.** `without_overlapping()` and `on_one_server()` recognize a task by its `name(...)`, or else by its function, job or command. If you schedule the same function more than once, give each a name. Without names they are told apart by their order in the schedule, so changing that order during a deploy can mix up their locks.

**Timezones.** Cron expressions and the `weekdays()`/`between()`/`when()` filters are evaluated in the task's timezone: `APP_TIMEZONE` by default (UTC unless set; an unknown name fails at boot), or per task with `.timezone("Europe/London")`. `s.call(send_reminders).daily_at("18:00").timezone("Europe/London")` fires at 18:00 London time in both GMT and BST. On DST changes a time that does not exist locally (e.g. 01:30 when clocks spring forward) is skipped that day, and one that occurs twice runs twice. `schedule:list` shows each task's next run with its UTC offset (and `"timezone"` in `--json`). Storage and `karu.dates.now()` stay UTC — see "Dates and timezones" below.

**Outcomes.** `await app.schedule.run_due_report(app)` runs every due task and returns a `ScheduleRunReport` (`ran`, `failed`, `skipped` name lists, `ok`, and `outcomes` with `status`, `duration_ms`, `error`, `reason`); `run_due()` returns just the `ran` names. A task skipped because another server already ran it this minute (`on_one_server()`) or because its previous run still holds the lock (`without_overlapping()`) is reported as skipped with that reason, not as "not due". Task errors also go to the app error reporter.

**One task now.** `await app.schedule.run_task(app, task)` runs one entry of `app.schedule.tasks`, due or not, and returns its `TaskOutcome`. Its events, logs and `without_overlapping()` work as in the schedule, while `when()`, `between()` and `on_one_server()` don't count. `app.schedule.key_of(task)` gives a text that tells the task apart from the others in every process, for example to store its last run. Tasks that share a `name(...)` have the same key. A command that runs this way leaves the signal handlers of a web server alone.

### Running workers and process signals

`queue:work`, `schedule:work`, `serve` and `reverb:start` stop gracefully on `SIGTERM` or `SIGINT` (Ctrl+C): the in-flight job/task/request finishes, ticks stop, `on_shutdown` hooks run and the process exits **0** — the same for all four, so a supervisor can treat any non-zero status as a failure (`serve` used to exit `-15` because uvicorn re-raised the signal). Exit codes: `0` success or graceful stop; `1` command error or failed boot; `2` a wrong argument or option; `130` Ctrl+C before the app finished starting.

**App commands run through your app's entrypoint.** `queue:work`, `schedule:work`, `serve` and `migrate` need your `App`, so they run through the file that calls `karu.run(options)` (the starter's `main.py`). The `karu` console script has only standalone commands (`list`, `info`, `key:generate`, `new`, ...); run inside a project, it hands any other command to that entry file, `./main.py` or the file named by `$KARU_APP`, by `exec`ing `python main.py <args>`. So `exec .venv/bin/karu queue:work` also works, and the signal still reaches the worker because the `karu` process is replaced. Outside a project it reports `No such command`.

```bash
# supervisor / shell script: `exec` replaces the shell so the PID is the worker's
exec .venv/bin/python main.py queue:work --queue=default

# from a test or script that must signal it later
.venv/bin/python main.py queue:work & WORKER=$!   # NOT `uv run python main.py ...`
kill -TERM "$WORKER"; wait "$WORKER"              # exit status 0 after a graceful drain
```

Make sure the signal reaches the Python process itself, not a wrapper: `uv run python main.py queue:work` leaves `uv` as the parent and `kill $!` signals `uv`, which is what made workers look like they ignore SIGTERM. In Python test helpers use `subprocess.Popen([<venv>/bin/python, "main.py", "queue:work", ...])` and `proc.terminate()`; with `uv run` use `uv run --no-sync` plus `exec`, or signal the process group.

Scheduler commands:

- `schedule:list [--json]` — list all registered tasks: cron, next run, guards (`no-overlap` for `without_overlapping()`, `one-server` for `on_one_server()`), filters. `--json` adds `without_overlapping`, `on_one_server` and `timezone`.
- `schedule:run` — run all due tasks once, printing `Running [name] ... DONE 12ms`, `Running [name] ... FAIL 3ms (RuntimeError: ...)` or `Skipping [name]: already ran on another server (on_one_server).` per task. Exits **1** if any task failed (so cron/CI notice), `0` otherwise; prints `No scheduled commands are ready to run.` only when nothing was due.
- `schedule:work [--interval=<sec>] [--quiet]` — run the scheduler loop until stopped, printing the same per-task lines each minute (`--quiet` hides them). Failures are reported but do not stop the loop.

The scheduler also logs `schedule.task.starting` / `schedule.task.finished` / `schedule.task.skipped` (info, with `task`, `duration_ms` or `reason`) and `schedule.task.failed` (warning) on the app logger.

### Dates and timezones (`karu.dates`)

Read time with `karu.dates.now()` (the scope's controllable clock; always an aware **UTC** datetime — store and compare in UTC). Calendar-day helpers use the app's `APP_TIMEZONE` (`cfg.app.timezone`, default `UTC`) unless you pass `tz=`:

- `today(tz=None)` — today's date in the app timezone (near midnight this differs from the UTC date).
- `local(value=None, tz=None)` — `value` (or now) converted to the app timezone, for display.
- `is_today(value, tz=None)`, `start_of_day(value=None, tz=None)`, `end_of_day(value=None, tz=None)` — local-day boundaries, returned as UTC instants (ready for `where_between("created_at", ...)`). A plain `date` argument is a local calendar date.
- `app_timezone()` — the active app's `tzinfo` (UTC outside a scope).
- `parse`, `add_days`/`add_hours`/`add_minutes`/`add_months`, `diff_in_days`/`diff_in_seconds`, `is_past`/`is_future` work on UTC instants.

Outside an app scope the default timezone is UTC. Changing `APP_TIMEZONE` from `UTC` changes what `today()`/`is_today()`/`start_of_day()`/`end_of_day()` return.

## Observability (`karu.metrics`, `karu.tracing`)

> For full production deployment, logging, metrics, and tracing setup, see [Deployment and Observability](deployment-and-observability.md).

- **Metrics:** Opt in via `Options(metrics=MetricsConfig(path="/metrics", auth_token=...))`. Exposes per-`App` Prometheus text exposition for HTTP requests/latency/in-flight, DB pool gauges, and queue depth/job outcomes (excluded from OpenAPI specs).
- **Tracing:** Pass `Options(tracer=OTelConfig(...))` / `RecordingTracer()` or enable via `TRACING_ENABLED=true` (`karu[otel]`). Spans automatically cover `http.request`, `db.query`, `http.client`, `queue.dispatch`, and `queue.process`; use `async with karu.tracing.start("my.span"):` for custom spans. Incoming W3C `traceparent` headers are extracted (unless `TRACING_IGNORE_INCOMING_HEADERS=true`) and propagated by `karu.httpclient`.

## Console (`karu.console`)

Commands implement the `Command` protocol (`name: str`, `description: str`, `async def handle(self, c: ConsoleContext) -> int`). `ConsoleContext` includes injectable prompt helpers (`ask()`, `secret()`, `confirm()`, `confirm_to_proceed()`, `search()`) and Rich output helpers (`echo()`, `info()`, `warning()`, `error()`, `table()`).

- **The app.** `c.app` is the running app, or `None` outside one. `c.require_app()` returns it, and `c.require_service("cache", "Cache manager")` returns `app.cache`. Without an app or that service, the command ends with an error message and exit code 1.
- **Non-interactive input.** When stdin is closed or empty (cron, `docker exec` without `-i`, `</dev/null`), `ask()`/`confirm()` return their default instead of raising `EOFError`; `confirm_to_proceed()` then prints `Command cancelled: no interactive input. Re-run with --force.` and returns `False` (built-ins exit 1). An answer can also be piped in, so a pipe that stays open without one, as some process managers and `subprocess.PIPE` leave it, makes the command wait. Use `--force`, or `</dev/null`, in scripts.
- **Passwords.** `secret("Password")` asks without showing what is typed, and returns it with its spaces. It reads a piped answer too, and returns `""` when there is none.
- **Markup.** `info()`/`warning()`/`error()` print the message as plain text, so user data containing `[...]` is never interpreted; pass `markup=True` to use Rich markup. Lines are never soft-wrapped, so long paths stay copyable. `table()` renders `str` cells as plain text too (`markup=True` interprets them); pass `rich.text.Text` (e.g. `Text("UP", style="green")`) or any Rich renderable for styled cells.
- **Arguments and options.** Declare them with [Click](https://click.palletsprojects.com/en/stable/parameters/) in `params`, and read the parsed values from `c.params`:

  ```python
  import click
  from karu.console import ConsoleContext


  class ImportCommand:
      name = "app:import"
      description = "Import a price list."
      params = (
          click.Argument(["path"], type=click.Path(exists=True)),
          click.Option(["--limit"], type=int, default=100, show_default=True, help="Rows to read."),
          click.Option(["--dry-run"], is_flag=True, help="Show what would change."),
      )

      async def handle(self, c: ConsoleContext) -> int:
          if c.params["dry_run"]:
              c.info(f"Would import {c.params['limit']} rows from {c.params['path']}.")
          return 0
  ```

  Click converts and checks the values, and writes the `--help` text. A wrong or unknown option exits with 2 before `handle()` runs, and suggests a close match. A command without `params` takes no arguments. To call `handle()` directly in a test, fill in the values with `ConsoleContext(app=app, params=parse_params(command, ["--limit=5"]))` (`parse_params` is in `karu.console`).
- **Options every command has.** `--force` sets `c.force`, which skips `confirm_to_proceed()`. `--isolated` skips the run while another one is going, and exits with 0, or with the code in `--isolated=<code>`; it uses the app's cache lock (implement `Isolation` from `karu.console.command` to choose the lock's name and expiry). They go after the command's name. A command that declares one of these itself, or `-h`, stops startup.
- **Unknown commands** suggest close matches; `migrate:rollback` explains that migrations are forward-only.

Standalone `karu` CLI commands (no `App` required): `help [command]`, `list`, `info`, `key:generate [--show] [--env-file=<path>] [--force]` (asks before it replaces a key in production), `docs:search <query> [--limit=<n>]` (searches bundled `karu.docs` via `karu.docs.search_docs()`), `new <name> [--dir=<path>] [--force] [--api | --jinja] [--auth] [--admin] [--teams] [--db=sqlite|postgres] [--redis] [--karu-source=...] [--no-git]` (see [Frontend and Inertia](frontend-and-inertia.md#scaffolding-new-apps-karu-new)).

`app.commands` holds only explicitly registered commands; `Console(app=app, commands=app.commands)` merges `default_commands()`: `docs:search <query> [--limit=<n>]`, `route:list [--json] [-v]` (`-v` lists middleware names; `--json` rows include `middleware_names`), `openapi:export [-o|--output=<path>] [--title=<title>] [--version=<version>]`, `verify [--manifest] [--browser] [--report=<path>] [--no-report] [--json] [--no-structure] [--strict]`, `serve [--host=<host>] [--port=<port>] [--reload]` (defaults: `SERVER_HOST`/`SERVER_PORT`), `reverb:start [--host=<host>] [--port=<port>] [--path=<ws_path>]` (standalone Reverb WebSocket server, defaults: `SERVER_HOST`, port `8080`, path `/ws`), `vendor:publish`, `event:list`, `queue:*`, `make:job`, `schedule:*`, `cache:clear`, `cache:prune`, `feature:purge [names...]`, `feature:override <name> <on|off>`, `feature:reset <name>`, `i18n:extract [locales...]`, `i18n:check [locales...]`, `search:import [index] [--chunk=<size>]`, `search:flush [index]`, `search:status`, `workflow:list [--status=<status>] [--limit=50]`, `workflow:inspect <run_id>`, `workflow:cancel <run_id>`, `workflow:retry <run_id>`, the `make:*` generators below, (when the AI extra / `pydantic_ai` is installed) `ai:prune --days=<days>`, and (when the DB extra / `sqlalchemy` is installed) `migrate`, `migrate:fresh`, `migrate:status`, `migrate:check`, `schema:dump`, `token:create`, `token:list`, `token:revoke`, `token:prune`, `db:seed [--seeder=<name>] [--mute-events] [--force]` (`--class` is an alias of `--seeder`).

### Generators (`make:*`)

Generators write into the app root (`--dir=<path>` overrides the directory), print app-relative paths, create missing package `__init__.py` files and refuse to overwrite an existing file without `--force`. Every stub passes the scaffold's ruff and ty configuration. When a registry tuple is missing (or `--dir` points elsewhere), the command prints how to register the class instead. Apps that keep `app/migrations/` directly under `app/` (created before `app/database/`) keep their folders.

| Command | Writes |
| --- | --- |
| `make:model <Name> [field:type ...] [-m\|--migration] [-f\|--factory] [--table=<name>]` | `app/models/<snake>.py` (a SQLAlchemy model with `id`, the [fields](#fields-of-a-model) or `name`, and timestamps, and `app/models/base.py` if it is missing), exported from `app/models/__init__.py`; `-m` adds a `create_<table>` migration, `-f` an `app/database/factories/<snake>_factory.py` `Factory` |
| `make:migration <name> [field:type ...]` | `app/database/migrations/m<ts>_<name>.py`; `create_<table>` writes `schema.create(...)`, `add_<col>_to_<table>` writes `schema.alter(...)`, with the given [fields](#fields-of-a-model) or `<col>`. Added columns may be empty, because older rows have no value for them. Timestamps always increase (two migrations in the same second keep creation order), duplicate names are rejected, and the migration is appended to `MIGRATIONS` in `app/database/migrations/__init__.py` |
| `make:handler <Name>` | `app/handlers/<snake>.py` with an `index` handler. With pages in `resources/js/pages/` it renders `<Name>/Index` and writes that page, with `resources/views/layouts/base.html` it does the same with `pages/<snake>/index`, and otherwise, or when the name starts with `Api`, it answers in JSON, with the actions of `--actions=index,show,store,update,destroy` (by default `index`). Prints the route to add |
| `make:test <Name>` | `tests/feature/test_<snake>.py` using the `client` fixture from `tests/conftest.py`, or `TestClient(create_options())` when there is none. It requests the first `GET` route of the handler of that name that has no parameter, middleware or domain, and `/up` without one |
| `make:event <Name>` | `app/events/<snake>.py` frozen dataclass |
| `make:listener <Name> --event=<Event>` | `app/listeners/<snake>.py` async listener function, added with its event to `LISTENERS` in `app/listeners/__init__.py`. Writes `app/events/<event>.py` too if it is missing |
| `make:command <Name> [--command=<app:name>]` | `app/commands/<snake>.py` console command class, added to `COMMANDS` in `app/commands/__init__.py` |
| `make:seeder <Name>` | `app/database/seeders/<snake>_seeder.py` `<Name>Seeder = seeder(...)`, added to `SEEDERS` in `app/database/seeders/__init__.py` |
| `make:job <Name>` | `app/jobs/<snake>.py` queue job, added to `JOBS` in `app/jobs/__init__.py` (see Queues above) |
| `make:notification <Name>` | `app/notifications/<snake>.py` `Notification` subclass, and the migration of the `notifications` table if the app has none (not with `--dir`) |
| `make:workflow <Name>` | `app/workflows/<snake>.py` durable `Workflow` subclass, added to `WORKFLOWS` in `app/workflows/__init__.py`. The first time, it also adds the migration of the workflow tables (not with `--dir`); pass that tuple to `Options(workflows=WORKFLOWS)` |
| `make:agent <Name>` | `app/agents/<snake>.py`, a Pydantic AI `Agent`. Needs `karu[ai]` |
| `make:mail <Name>` | `app/mails/<snake>.py` `Mailable` class |
| `make:policy <Model>` | `app/models/<model>_policy.py` with a `<Model>Policy` class whose abilities allow nobody until you write them. Needs that model and `User` |
| `make:package <name>` | A folder `karu-<name>` beside the app, or in `--dir`, with a [reusable package](structure-and-config.md#modular-packages-package-registrar-and-builder) that passes its own check and registers nothing yet. Never overwrites a folder |

### Fields of a model

```bash
python main.py make:model Post author:User title body:text 'published_at?' -m -f
```

Each field is `name:type`, and the model, its migration and its factory all get it. The types are `string`, `text`, `int`, `bigint`, `float`, `bool`, `decimal`, `date`, `time` and `datetime`. A `string` holds 255 characters. Without one the name decides: `published_at` is a `datetime`, `starts_on` a `date`, `is_open` a `bool`, `views_count` an `int`, and most others a `string`. End the field with `?` when it may be empty, in quotes because some shells expand it.

`make:model User` writes a user who can sign in, as `karu new --auth` has it: `name`, a unique `email`, `password`, a remember token and `email_verified_at`, with the methods that [login and email verification](authentication.md) call. Fields you name come after these. It says what to add to `app/bootstrap.py`; an app that has a `User` already, such as a React app or one made with `--auth`, keeps its own.

The name of a model as the type makes a relation: `author:User` writes the column `author_id` with an index and a foreign key to `users`, and the relation `author`. A user who has posts can't be deleted (`on_delete="restrict"`); when the field may be empty, the posts stay and their `author_id` is emptied. Write `on_delete="cascade"` in the migration, before you run it, if the rows should be deleted too.
