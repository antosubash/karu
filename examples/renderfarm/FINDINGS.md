# Render Farm — Framework Findings

All findings were observed while building this app. "Verified" = reproduced by a test or a manual run against
Postgres + Redis. Paths under `packages/karu/src/karu/` are abbreviated `karu/`.
Laravel references: `GO` = `/home/user/laravel-ref/laravel-go-framework`, `PHP` = `/home/user/laravel-ref/laravel-php/src/Illuminate`.

## Friction summary

1. **Process-locality of in-memory state (biggest source).** Batch callbacks, chain catch hooks and queued-listener routing live in
   per-process dicts or the default connection, so anything multi-process breaks silently (F1, F2, F3, F4).
2. **Lifecycle/shutdown.** One DB error kills the whole worker (F6). (F5, the SIGTERM claim, was refuted on review.)
3. **Model ergonomics.** Relationship resolution and `create()` defaults need workarounds (F7, F8).
4. **Config defaults/docs.** Colliding `/storage` prefixes, `.env` discovery, memory-cache errors surfacing late (F10).

Pattern: single-process tests pass; the bugs only appear with two real processes. Contract tests should run two `App`s on one DB.

## F1. Batch `then/catch/finally` callbacks are process-local — High (verified)
- **Symptom:** callbacks never fire when another process finishes the last job; the dispatcher's `_hooks` entry is never removed (leak).
- **Repro:** `tests/test_renderfarm_queue_features.py` (two `App`s sharing one DB; dispatch on A, work on B) and the integration test.
- **Cause:** `karu/queue/batch_database.py:36,114,189` (`self._hooks` dict); fired via `fire_batch_hooks` (`:116,139,170`).
- **Workaround:** DB-based finalization via atomic status claim (`renderfarm/services/finalize.py`).
- **How Laravel handles it:** Go encodes the callbacks with the batch and registers them in `Options.Jobs` so any worker can run them
  (`GO/queue/batch.go` ~84-130, 216-250); PHP wraps them in `SerializableClosure` (`PHP/Bus/PendingBatch.php:284`). **Karu deviates** (likely bug).

## F2. Chain `catch_fn` is process-local — High (verified)
- **Symptom:** a chain link failing on another worker never runs the catch callback.
- **Cause:** `karu/queue/manager.py:69,134,147,156` (`_chain_catch_hooks`).
- **Workaround:** `JobFailed` listener (`renderfarm/listeners.py`).
- **How Laravel handles it:** the catch callback is serialized with the chain (`GO/queue/chain.go` ~22-127; PHP `Bus/PendingBatch`/`Queue/CallQueuedClosure`). **Karu deviates.**

## F3. Queued listeners always dispatch on the default connection — Medium (verified)
- **Symptom:** with worker on `redis` and default `database`, the queued `RenderCompleted` listener job landed on `database` and was never run by that worker.
- **Cause:** `karu/_boot_phase5.py:133-142` (`wire_queued_events` calls `app.queue.dispatch(job, queue=reg.queue)` with no connection).
- **Workaround:** run workers on both connections / keep the listener work idempotent.
- **How Laravel handles it:** listeners may define `$connection`/`viaConnection()` (`PHP/Events/Dispatcher.php:687-717`). **Karu deviates** (missing option).

## F4. `QUEUE_DRIVER=redis` cannot use batches — Medium (verified)
- **Symptom:** `QueueError("Job batches on shared queues require a shared BatchRepository.")` on `dispatch_batch`.
- **Cause:** `karu/_boot_phase5.py:195-208` attaches `DatabaseBatchStore` only when the default driver is `database`.
- **Workaround:** default connection `database`, redis as an extra `Options.queue_connections` entry.
- **How Laravel handles it:** batch repository is independent of the queue connection (`queue.batching` in `laravel-php/config/queue.php:107-112`; `PHP/Bus/BusServiceProvider.php:48-58`). **Karu deviates.**

## F5. `queue:work` does not stop gracefully on SIGTERM — ~~Medium/High~~ **REFUTED on review**
> **Review note:** this finding does not hold. `App.stop_event` exists (`karu/app.py:128`), so
> `queue:work` installs SIGTERM/SIGINT handlers. A worker started directly
> (`.venv/bin/python main.py queue:work`) and sent SIGTERM exits gracefully and prints
> `Processed 0 job(s).` The original test signalled the `uv run` wrapper process, which
> does not forward the signal to the worker. That is a deployment note (run workers without the
> `uv run` wrapper, or via `exec`), not a Karu bug. See `../FRICTION-ANALYSIS.md`.

- **Symptom:** SIGTERM kills the worker immediately (exit −15); the in-flight job stays reserved until `retry_after`.
- **Cause:** `karu/queue/commands.py:71-81` installs signal handlers only if `app.stop_event` exists; `App` has none.
- **Workaround:** none for deployments besides short `retry_after`.
- **How Laravel handles it:** `listenForSignals` with `pcntl_signal` finishes the current job (`PHP/Queue/Worker.php:248,1000-1005`); Go tests it (`GO/queue/queue_test.go:997`). **Karu deviates.**

## F6. A DB error in batch bookkeeping crashes the whole worker — High (verified on SQLite)
- **Symptom:** `queue:work --concurrency=2` on SQLite: `database is locked` in `record_success` escapes `Worker.run`, process exits.
- **Cause:** `karu/queue/worker.py:66,144,258` (`await task` re-raises; bookkeeping after the handler is not guarded). `PRAGMA busy_timeout=5000` (`karu/db/engine.py:60`) did not prevent it.
- **Workaround:** use Postgres for multi-worker runs.
- **How Laravel handles it:** the worker catches `Throwable` per job and emits `JobExceptionOccurred`/`JobReleasedAfterException` (`PHP/Queue/Worker.php` ~339,517,578,649); Go sets the same busy timeout (`GO/db/sqlite/sqlite.go:60`). **Karu deviates** (resilience).

## F7. Relationships to models imported under `TYPE_CHECKING` are not resolved — Medium (DX)
- **Symptom:** `ValueError: Cannot infer target model for Scene.renders…` although annotated with the class.
- **Cause:** `karu/model/_rel_resolve.py:76-94` (annotation is a string that fails to resolve; `target=` explicit is the only other escape).
- **Workaround:** `target=` or import the related model at module bottom (used here).
- **How Laravel handles it:** relations take class strings/`::class` (`PHP/Database/Eloquent/Concerns/HasRelationships.php`), so no import cycles. **Karu deviates from Laravel ergonomics** (Go has no such issue).

## F8. `model.create()` ignores dataclass defaults for omitted fields — Medium (DX)
- **Symptom:** `NOT NULL constraint failed: renders.status` when the field has a dataclass default.
- **Cause:** `karu/model/crud.py:152` inserts only the supplied keys.
- **Workaround:** pass every field.
- **How Laravel handles it:** `protected $attributes` defaults are applied on new models (`PHP/Database/Eloquent/Concerns/HasAttributes.php`). **Karu deviates.**

## F9. `task.both` result types infer as `T | Awaitable[T]` under `ty` — Low (DX)
- **Workaround:** `typing.cast`. **How Laravel handles it:** no equivalent (`Concurrency::run` is untyped; PHP/Concurrency).

## F10. Smaller DX frictions
- Built-in private and public disks share `url_prefix="/storage"` (route collision); custom `LocalDisk`s need an options-time `Encrypter` for signed URLs. *Laravel:* `config/filesystems.php` gives `public` the `/storage` link and local disks no URL; **deviates**.
- `after_commit=True` default silently defers dispatch under `RefreshDatabase`. *Laravel:* same option, default `false` in `laravel-php/config/queue.php:44,53`; **deviates on default**.
- Unique jobs / `WithoutOverlapping` / `RateLimited` / `--isolated` with a memory cache on a shared driver fail only at dispatch/advance time (not at boot). *Laravel:* uses the default cache store silently (`PHP/Bus/UniqueLock.php`); **Karu is stricter, arguably better, but should fail at startup**.
- `.env` is discovered only from cwd/parents; apps outside the repo root need `read_env(APP_ROOT)`. *Laravel:* app base path is explicit; **matches in spirit**.
- Postgres needs `postgresql://` + `psycopg` (no asyncpg). *Laravel:* no equivalent.
- `JobProcessed` fires with an error on release/retry — **matches** Go (`GO/queue/worker.go:39-48,146`); not a bug.
- `--stop-when-empty` exits with delayed jobs pending — **matches** Laravel (`PHP/Queue/Worker.php:443`).
