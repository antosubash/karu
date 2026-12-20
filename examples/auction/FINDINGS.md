# Auction House — framework findings

Every item below was reproduced while building/testing this app (verified, not speculated).
"Laravel" = Laravel PHP (`/home/user/laravel-ref/laravel-php`); "Go" = Laravel for Go
(`/home/user/laravel-ref/laravel-go-framework`, the direct baseline); "Reverb" =
`/home/user/laravel-ref/laravel-reverb`.
Verdicts: **deviates** (likely bug/regression vs. baseline), **matches** (inherited limitation),
**no equivalent**.

Where the friction came from (counted over this build): ~45 % *concurrency/robustness of the
distributed primitives* (items 1–3), ~25 % *missing wiring hooks / typing gaps* (5, 8, 9, 10),
~20 % *test-harness surprises* (4, 6, 7, 11), the rest docs/noise. Docs were good; the sharp
edges are at the boundary between "works in one process" and "works under real concurrency".

---

## 1. Rate limiter fails closed with spurious 429s under ordinary local concurrency — **High**
- **Symptom:** one uvicorn process, `Throttle(max_attempts=2400, decay_seconds=60)`, 150 concurrent
  `GET /api/ping` → ~80 responses `429` with `X-RateLimit-Remaining: 0` (limit never reached).
  Real bidders hit it in the two-node bid storm (96 bids → `[201, 422, 429]`).
- **Repro:**
  ```python
  # Redis cache, one route behind Throttle(max_attempts=2400, decay_seconds=60)
  await asyncio.gather(*(client.get("/api/ping") for _ in range(150)))  # many 429
  ```
- **Cause:** `packages/karu/src/karu/rate/limiter.py` `RateLimiter.attempt` (≈ lines 128–170):
  optimistic `compare_and_swap` loop capped at `_CAS_RETRIES = 16` with **no back-off**; when the
  retries are exhausted it returns `Quota(allowed=False)` ("Fail closed ... under heavy
  contention"), which the middleware renders as a normal 429. All requests of one IP share one key
  so contention is guaranteed.
- **Workaround:** `AUCTION_API_THROTTLE=0` disables the IP throttle in the integration harness and
  the storm is capped at 40 in-flight requests.
- **How Laravel handles it:** *deviates.* Laravel increments atomically:
  `laravel-php/src/Illuminate/Cache/RateLimiter.php:160-182` (`increment()` → `cache->add` +
  `cache->increment`, i.e. Redis `INCR`). Go uses CAS too but **backs off between tries and returns
  an explicit error, not a "denied" quota**: `laravel-go-framework/rate/rate.go:250-285`
  (`backOff(ctx, lost)`, `"the count ... kept changing while it was counted"`). Karu's
  `RedisCacheStore` already has an atomic `increment` (INCR script) it could use.

## 2. Redis client pool exhaustion → HTTP 500 `MaxConnectionsError` — **High**
- **Symptom:** same 150-concurrent run: ~50 × `500`, log `error='Too many connections'
  error_type=MaxConnectionsError`.
- **Cause:** `packages/karu/src/karu/redis/connections.py:52` builds `aioredis.from_url(url, ...)`
  with redis-py's defaults: a plain `ConnectionPool` capped at 100 that **raises** when empty rather
  than waiting; there is no `max_connections`/`BlockingConnectionPool` knob in `Options`,
  `RedisConfig` or the env. Every cache op, lock poll (`AtomicLock.block`), rate-limit hit and queue
  pop shares that one pool per node, so ≥100 in-flight requests crash.
- **Workaround:** keep in-flight requests < 40 per node (test harness). No app-level fix exists
  (cannot inject a client).
- **How Laravel handles it:** *deviates.* Go uses go-redis (`laravel-go-framework/redis/redis.go:269`
  `goredis.NewClient(options)`), whose pool **blocks** up to `PoolTimeout` when exhausted and whose
  size is configurable from the URL/options. PHP opens per-request connections configured in
  `config/database.php` (no shared bounded pool).

## 3. Lock + row-lock correctness holds, but the "unsafe" control really corrupts — informational
- Not a bug: with `AUCTION_LOCK_MODE=both|redis|row` 96 bids from 24 bidders over 2 processes stay
  consistent; with `none` the integration test observed e.g. `bid_count 2 != rows 4` (lost update).
  `AtomicLock.block()` (`cache/lock.py`) and `lock_for_update()` both work as documented.
- **How Laravel handles it:** matches. `Cache/Lock.php:114-139` (`block` polling loop, same
  semantics), `Illuminate/Cache/RedisLock.php` (SET NX PX + Lua owner-checked release).

## 4. `sqlite+aiosqlite:///:memory:` cannot serve concurrent requests — **Medium** (test ergonomics)
- **Symptom:** while one task is inside `db.transaction()`, any other task running a plain read
  fails with `DBError: (sqlite3.OperationalError) cannot start a transaction within a transaction
  [SQL: BEGIN]` → 500. `TestClient` defaults to `:memory:`, so `asyncio.gather` of requests breaks
  although production code is fine.
- **Repro:** two concurrent `post_json` calls, one of them writing in a transaction (see
  `tests/test_auction_bidding.py::test_concurrent_bidders_in_one_process_stay_consistent`).
- **Cause:** single shared connection (`db/engine.py` memory handling) + standalone reads emitting
  their own `BEGIN` (`db/engine.py:258 execute_standalone`).
- **Workaround:** file-backed SQLite (`DB_URL=sqlite+aiosqlite:///<tmp>/x.db`) for concurrency tests.
- **How Laravel handles it:** no equivalent — PHP request handling is synchronous so one PDO
  connection is never shared by interleaved tasks.

## 5. Query-builder rows return timestamps as `str` on SQLite, `datetime` on Postgres — **Medium** (DX)
- **Symptom:** `row = await db.table("auctions").first(); row["ends_at"].isoformat()` works on
  Postgres, raises `AttributeError: 'str' object has no attribute 'isoformat'` on SQLite (the unit
  tests). Model hydration (`model.query`) parses correctly, so only raw `db.table()` users hit it.
- **Cause:** raw rows bypass the model hydration/type decoding (`model/hydrate.py`); SQLite stores ISO
  text.
- **Workaround:** use `model.query(...)` for anything touching timestamps (relay, SSE).
- **How Laravel handles it:** matches for the query builder (`DB::table()` returns raw driver
  strings; casting only happens in Eloquent), but Laravel's docs state it prominently.

## 6. No hook to register named rate limiters at boot — **Low/Medium** (DX)
- **Symptom:** `Throttle.named("api")` needs `app.rate_limiter.for_("api", fn)`, but there is no
  `Options`/`Registrar` method for it and `Options.register(registrar)` has no `App`. Only code that
  *builds the `App` itself* can register one (tests do), which `karu.run(options)` users cannot.
  I fell back to unnamed `Throttle(max_attempts=...)`.
- **Cause:** `package.py` `Registrar` lists ~25 registration methods, none for limiters.
- **How Laravel handles it:** *deviates.* `RateLimiter::for()` is called from
  `AppServiceProvider::boot()` (`laravel-php/src/Illuminate/Cache/RateLimiter.php`, `for()`); Karu's
  `Package` has no boot-with-app phase. Go: no `For` registration found in `rate/rate.go` either.

## 7. `Registrar.listen()` / `Options.listeners` tuples cannot declare a *queued* listener — **Low** (DX)
- **Symptom:** queued listeners exist (`Dispatcher.listen_queued`, `ListenerRegistration(queued=True,
  queue=..., name=...)`) but `Registrar.listen(event, handler, *, after_commit, name)`
  (`package.py`) has no `queued`/`queue`, and 2/3-tuples in `Options.listeners` carry only
  `after_commit`. I had to import `ListenerRegistration` from `karu.event` (works, but undocumented
  in `async-and-operations.md`, which only mentions `after_commit`).
- **How Laravel handles it:** deviates in ergonomics. Laravel marks the listener class
  `implements ShouldQueue`; Go has first-class `laravel.ListenQueued(...)`
  (`laravel-go-framework/listen.go:19-24`).

## 8. `ChannelHub` is single-process; multi-node fan-out is entirely the app's problem — **Medium** (documented gap)
- **Symptom:** a bid accepted by node A never reaches sockets on node B (docs: "Distributed
  multi-node Reverb ... deferred to v0.2.0+"). Presence is per node too. I built a DB-polling
  `Tick` relay (`auction/realtime/relay.py`) with de-dup on `bid_id`; it costs a query per tick per
  node and has ≥ tick-interval latency.
- **How Laravel handles it:** Laravel Reverb scales horizontally via Redis pub/sub:
  `laravel-reverb/src/Servers/Reverb/Publishing/RedisPubSubProvider.php` (+ `RedisClient.php`)
  relays every broadcast/presence event between nodes. Karu has **no equivalent yet**.

## 9. WebSocket handshakes run no middleware, so auth is bespoke — **Low** (DX)
- `router.websocket()` skips HTTP middleware (documented), so `via()` can't protect `/ws`. I
  authenticate with `?token=` (query strings end up in access logs) and stash the user in
  `ws.state`. There is no equivalent of an authorised handshake or a `/broadcasting/auth` endpoint.
- **How Laravel handles it:** deviates by design: `Illuminate/Broadcasting/BroadcastController`
  authenticates via a normal HTTP route (`/broadcasting/auth`) that reuses web/API middleware and
  returns a signed channel auth; the socket itself carries no credentials. Go:
  `laravel-go-framework/broadcast/connection.go`.

## 10. `Factory.state()` / `count()` return `Factory[M]`, not the subclass — **Low** (typing)
- `class AuctionFactory(Factory[Auction]): def expired(self) -> AuctionFactory: return
  self.state(...)` fails `ty check` (`expected AuctionFactory, found Factory[Auction]`), so
  domain-specific state helpers must be annotated `Factory[Auction]`, losing chaining of custom
  methods (`AuctionFactory().expired().other_state()` doesn't type-check).
  Cause: `factory/factory.py:143-154` annotate `-> Factory[M]` instead of `Self`.
- **How Laravel handles it:** Laravel's fluent factory methods return `static`
  (`Database/Eloquent/Factories/Factory.php`, `state()`, `count()`); Go has no inheritance.
  → deviates from PHP.

## 11. Test-harness paper cuts — **Low** (DX)
- `client.with_precognition()` returns a `PrecognitionClient` with `get/post/...` but **no
  `post_json`**, although `TestClient.post_json` is the documented way to send JSON.
- `MailFake.assert_queued()` requires a mailable class (`TypeError: missing 'mailable_cls'`)
  while `assert_sent()` accepts none; docs list both without signatures.
- `fake_events()` intercepts dispatch, so listeners don't run: you cannot assert an event *and*
  its listener side effects in one test (use `except_=` or two tests).
- `TestClient`'s clock is frozen at construction; `date.now()` outside a client scope is the
  real clock, so `date.add_days(date.now(), 1) - date.now() != 1 day` in plain tests.
- **How Laravel handles it:** `Mail::fake()->assertQueued(Foo::class)` also takes a class, but
  `assertQueuedCount()`/`assertNothingQueued()` cover the "any" case; `Event::fake([X::class])`
  selectively fakes (same as Karu's `except_`).

## 12. `on_one_server` election slot comes from each process's own wall clock — **Low** (inherited)
- `schedule/_helpers.py:acquire_schedule_guards`: key = `schedule:once:<sha>:<%Y%m%d%H%M>` from
  `app.clock.now()` *per process* (+ the key is set before the task runs). Two schedulers that
  straddle a minute boundary both run the task; if the winner crashes the task is lost for that
  minute. The integration test therefore starts both `schedule:run` processes early in a minute
  (`_wait_for_second_in_minute`). Closing is idempotent (row lock) so the app is safe regardless
  (`test_two_close_commands_without_election_...`).
- **How Laravel handles it:** matches. `laravel-php/src/Illuminate/Console/Scheduling/
  CacheSchedulingMutex.php:39-47` uses `mutexName.$time->format('Hi')` with a 3600 s lock — the same
  minute-slot design (Laravel passes the single `startedAt` of the `schedule:run` invocation).

## 13. Noise: `security.trusted_proxies_wildcard` warning on every CLI command — **Low**
- Any `main.py <command>` with no `.env` (APP_ENV defaults to `production`, `TRUSTED_PROXIES` to
  `*`) prints the warning even for `route:list`/`migrate`. Harmless but pollutes worker/scheduler
  logs. **Laravel:** no equivalent (TrustProxies is HTTP-only).

## Docs / DX notes (not bugs)
- `abort()` returning a `Response` (instead of raising) is documented, but easy to forget; I used
  exceptions (`NotFoundError`, `UnauthorizedError`) everywhere. Laravel's `abort()` throws.
- `model.attach_missing`, `HasOneOfMany(order_by=..., direction=...)`, `where_contains_if`,
  `lock_for_update().find()` all worked first time and are not obvious from the docs index; a
  "recipes" page (locking, queued listeners, WS auth) would remove most of the guessing here.
