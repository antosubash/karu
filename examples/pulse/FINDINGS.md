# Pulse — Findings against Karu

All findings were reproduced while building Pulse. Laravel references: `PHP` = `/home/user/laravel-ref/laravel-php`,
`GO` = `/home/user/laravel-ref/laravel-go-framework`. Karu paths are under `packages/karu/src/karu/`.
Classification: **deviates** (likely bug/regression), **matches** (inherited limitation), **no equivalent**.

## Bugs

### 1. `RateLimiter.attempt/hit` returns spurious denials under concurrency — HIGH
* **Symptom:** with a limit of 1,000,000/min, 50 concurrent requests → 32 denied (429); 90 → 72 denied. Fails closed.
* **Repro:** 50× `asyncio.gather(limiter.attempt("k", 1_000_000, 60))` on the Redis cache; count `False`.
  Integration repro: `test_karu_throttle_spurious_429_under_concurrency` (xfail when it hits).
* **Cause:** `rate/limiter.py:17` (`_CAS_RETRIES = 16`), loops at `:108`, `:158`: CAS with no backoff, then denies.
* **Workaround:** `pulse/middleware.py` `KeyThrottle._atomic` uses atomic `cache.increment` (+`touch`); verified exact across 2 processes. `PULSE_THROTTLE=karu` selects the stock path.
* **How Laravel handles it:** **Deviates.** `PHP src/Illuminate/Cache/RateLimiter.php` `increment()` uses atomic `add` + `increment`, no retry loop. `GO rate/rate.go` also CASes but with 100 tries and backoff, and returns an error rather than a false 429.

### 2. Redis connections capped at redis-py default pool (100) — MEDIUM
* **Symptom:** >100 concurrent Redis ops raise `MaxConnectionsError` → 500s under a 300-client burst.
* **Repro:** `asyncio.gather` of 300 `cache.get` on a Redis-backed app.
* **Cause:** `redis/connections.py:52` `from_url(url, decode_responses=…)` – no `max_connections`/pool option exposed.
* **Workaround:** keep burst concurrency <100 per process (ingest does one cache round-trip per request via `once_for`).
* **How Laravel handles it:** No direct equivalent — phpredis uses one connection per PHP process (`PHP src/Illuminate/Redis/Connectors/PhpRedisConnector.php`), so there is no shared pool to exhaust. Karu's async model needs a configurable pool.

### 3. `ExecResult.rowcount == -1` for multi-row Postgres upsert — MEDIUM
* **Symptom:** `upsert(rows, [...], [])` with `ON CONFLICT DO NOTHING` reports `-1`; naive callers count all rows as inserted.
* **Repro:** upsert 3 rows, 2 already existing, on Postgres; `result.rowcount`.
* **Cause:** `db/query_write.py:181` `exec_upsert` returns driver rowcount (psycopg gives -1 for executemany-style).
* **Workaround:** `returning=["event_uid"]` and count `result.rows` (`handlers/ingest.py`).
* **How Laravel handles it:** **Deviates.** `PHP src/Illuminate/Database/Query/Builder.php` `insertOrIgnore` returns the affecting-statement count.

### 4. `cache.flexible` background refresh is not tracked by `wait_background` — MEDIUM
* **Symptom:** after a stale read, `client.wait_background()` returns before the refresh finishes; tests must `sleep`-poll.
* **Repro:** `flexible` with expired fresh TTL, `await client.wait_background()`, read raw value → still old.
* **Cause:** `cache/repository.py:192` bare `asyncio.create_task` in `_schedule_refresh` (`:161`).
* **Workaround:** poll with `asyncio.sleep` in `test_pulse_api.py`.
* **How Laravel handles it:** **Deviates.** `PHP src/Illuminate/Cache/Repository.php` (`flexible`) uses `defer(...)`, which the test harness flushes; `GO cache/cache.go` + `background.go` make `WaitBackground` cover it.

### 5. Ticks run in every process, including `queue:work`, `schedule:run` and console commands — MEDIUM
* **Symptom:** a `queue:work` process executed 3 rollups in 4 s; every CLI invocation starts the tick runner.
* **Repro:** register a `Tick`, run `queue:work` with a 1 s interval, watch it fire.
* **Cause:** `_boot_phase5.py:240` starts `TickRunner` whenever ticks are registered; no host/role scoping.
* **Workaround:** `PULSE_TICKS` env flag gates `r.ticks(...)`; workers/schedulers run with `PULSE_TICKS=0`; multi-server dedupe via `cache.add` claim.
* **How Laravel handles it:** Laravel PHP has no in-process tick (Octane-only `Octane::tick`). **Deviates** from `GO ticks.go`, which has `Host` kinds and `Tick.When(host)`.

### 6. `task.both` type inference yields the coroutine (ty) — LOW
* **Symptom:** `total, (a, b) = await task.both(lambda: q.count(), async_fn)` → ty: "not iterable", `T1` = `CoroutineType`.
* **Cause:** `task/task.py:67` `Callable[[], Awaitable[T1] | T1]` is ambiguous for inference.
* **Workaround:** `typing.cast` (`handlers/metrics.py`).
* **How Laravel handles it:** No equivalent (PHP `Concurrency::run` is untyped).

## API gaps / DX friction

### 7. `Registrar.listen` cannot queue — MEDIUM (DX)
`package.py:124`: no `queued=`/`queue=`; must use `ListenerRegistration(queued=True, …)` in `Options.listeners` (`pulse/listeners.py`). Queued-listener jobs are fixed at `tries=3`. **How Laravel handles it:** deviates — `GO listen.go` `ListenQueued`; PHP `ShouldQueue` listeners with `$tries`/`$queue` properties.

### 8. No post-boot hook to register named rate limiters — MEDIUM (DX)
`Options` has no callback receiving the `App`, so `app.rate_limiter.for_("ingest", …)` is registered lazily in middleware (`KeyThrottle`). **How Laravel handles it:** deviates — `RateLimiter::for` in `ServiceProvider::boot` (`PHP src/Illuminate/Cache/RateLimiter.php`).

### 9. `current_app()` is typed `Any | None` — LOW (DX)
`_internal/scope.py:117`; every call site needs a guard (ty emits ~20 errors). Workaround: `pulse/runtime.py`. **How Laravel handles it:** `app()` helper always returns the container (PHP `Foundation/helpers.php`); deviates.

### 10. Raw table writes don't JSON-encode dicts — LOW (DX)
`db.table().upsert` with a dict raises a driver error (`sqlite3`: "type 'dict' is not supported"); needs `db.JSON(...)`. Raw reads return `str` on SQLite but `dict` on Postgres. **How Laravel handles it:** matches — the query builder doesn't encode arrays (Eloquent casts do).

### 11. Queue prefix not configurable via env — LOW
`queue/redis_driver.py:41` default `karu_q:`; sharing a Redis between apps requires building a `RedisDriver` by hand (`pulse/bootstrap.py`). **How Laravel handles it:** deviates — `config/queue.php` redis `prefix`/`REDIS_PREFIX`.

### 12. No public console flag parser — LOW (DX)
Only private `karu.console._args.flag_value`; Pulse copies a helper (`pulse/commands.py`). **How Laravel handles it:** deviates — `$this->option()` / `signature` parsing in `PHP src/Illuminate/Console/Command.php`.

### 13. Misc DX
* `client.travel(61)` → `AttributeError: 'int' has no 'tzinfo'` (`testing/client.py:123`); accept seconds or raise a clear `TypeError`. Laravel `travel(5)->seconds()` is explicit.
* Plan/docs say `query_into`; the real API is `r.validate_query`. Docs place HTTP errors in `_internal.errors`; they are exported from `karu.web`.
* `StartupError` takes `Sequence[Exception]`, not a message — surprising for ordinary "not configured" errors.
* `can_use_raw_json_fast_path` (`validation/validator.py:34`) rejects bodies with ordinary `": "` spacing, so the fast path is rarely taken (perf only).
* `APP_KEY` must be exactly 32 raw bytes; the error for a short key is clear but `.env.example` can't hint the format without `key:generate`.

## Where the friction concentrates
1. **Concurrency correctness of "distributed" primitives** (#1, #2, #3): the main real problems; unit tests with memory drivers hide them — only real Redis/Postgres under load shows them.
2. **Process-model/lifecycle** (#4, #5, #7, #8): behaviour differs between server, worker, scheduler and test contexts.
3. **Typing/ergonomics** (#6, #9, #12, #13): cheap to fix, most frequent papercuts.
