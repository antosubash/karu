# Karu Friction Analysis — five sample apps

Five apps were built in parallel to stress Karu's distributed and real-time features while
exercising the core surface: **Auction House**, **Render Farm**, **Kanban Live**, **Pulse**
and **Relay** (see [`PLAN.md`](PLAN.md)). Every app runs against real Redis and Postgres, and
its integration tests spawn real uvicorn nodes, `queue:work` workers and `schedule:run`
processes. Each app's raw findings are in its own `FINDINGS.md`. This document groups them
by root cause, ranks them, and proposes fixes.

Laravel is used **only as a reference** for behaviour (mainly Laravel for Go, which Karu
ports directly, plus Laravel PHP and Laravel Reverb). The fixes are designed for the Python
ecosystem and for Karu's own rules: zero global state, explicit wiring, and fakes for every
subsystem.

## TL;DR — where the friction comes from

1. **Single-process assumptions inside distributed primitives (8 of the 10 High-severity
   findings that survived verification).**
   - The affected primitives are the rate limiter, the Redis pool, batch and chain
     callbacks, the WebSocket hub and ticks.
   - Each works in one process and in the test suite. It breaks, often silently, as soon as
     a second process or real concurrency appears.
   - The single-process test tier never catches these. Only the multi-process integration
     tests did.
2. **The real-time stack is a bare hub, not a broadcasting system.**
   - Karu ported Laravel for Go's in-process socket hub but not its `broadcast` package.
     That package covers event-driven broadcasts, queued delivery, `ToOthers`, channel auth
     over HTTP, multi-node delivery and a test fake.
   - Four apps rebuilt pieces of that package by hand.
3. **Fail-fast and lifecycle gaps.**
   - Boot validation misses package-level env errors.
   - There is no startup hook.
   - Shutdown hooks run outside a scope.
   - Named limiters and queued listeners cannot be declared through the `Registrar`.
4. **Tests can pass while production behaves differently.**
   - `after_commit` listeners never fire under `RefreshDatabase`.
   - There is no WebSocket test client.
   - In-memory SQLite cannot serve concurrent requests.
   - CSRF token handling and the lack of `acting_as` make tests verbose.
5. **Typing and model paper cuts.**
   - These are individually small but hit every file: `current_app()` is typed as optional,
     `Factory.state()` does not return `Self`, and `model.create()` ignores dataclass
     defaults when given a dict.

Docs quality was **not** a major source of friction. Only a few docs errors were reported
(section F), and the Auction builder explicitly rated the bundled docs as good. The sharp edges are in runtime behaviour under concurrency, not in missing
documentation.

## Method and verification

- **Builders.**
  - Sonnet built Auction House, Render Farm, Kanban Live and Pulse; Opus built Relay, the
    hardest one.
  - Haiku built the coverage matrix ([`README.md`](README.md)) and ran the combined test
    suite.
- **Re-runs.** The orchestrator re-ran every app's suite. All five are green:
  - Auction: 57 passed.
  - Render Farm: 26 passed.
  - Kanban: 30 passed.
  - Pulse: 51 passed, plus 1 strict xfail that reproduces the rate-limiter bug.
  - Relay: 43 passed.
- **Independent checks.** 15 findings were re-checked by reading the source, by direct
  reproduction, or both.
  - **11 confirmed.**
  - **3 confirmed with a narrower scope:**
    - `model.create` defaults;
    - `after_commit` under `RefreshDatabase`;
    - ticks running in every process.
  - **1 refuted:** Render Farm F5, "workers ignore SIGTERM".
    - `App.stop_event` exists (`app.py:128`).
    - A worker started directly and sent SIGTERM shuts down gracefully.
    - The builder had signalled the `uv run` wrapper process, which does not forward the
      signal.
  - Findings not in this list are reported by their builder with a reproduction but were
    not independently re-checked.
- **Laravel labels.** Each issue is compared with the reference code in Laravel for Go, then
  Laravel PHP, and labelled as one of:
  - **Deviation:** Karu behaves differently from Laravel, so the issue is a likely bug.
  - **Inherited:** Karu matches Laravel, so the issue is an inherited limitation.
  - **No equivalent:** Laravel has nothing comparable.

## Ranked root causes

### A. Single-process assumptions in distributed primitives — highest impact

| Issue | Apps that hit it | Status | Laravel reference |
| --- | --- | --- | --- |
| Rate limiter: compare-and-swap (CAS) over a JSON value, 16 retries without back-off, then a non-atomic fallback write (`rate/limiter.py:104-135`). False 429s: 72 of 90 requests (Pulse), about 80 of 150 (Auction). | Auction, Pulse | Confirmed | **Deviation.** Laravel increments atomically (`Cache/RateLimiter.php:160-172`). |
| Redis pool: `aioredis.from_url(url)` with no pool options (`redis/connections.py:52`). redis-py 8.2.1 caps the pool at 100 and **raises** `MaxConnectionsError` (HTTP 500) instead of waiting. | Auction, Pulse | Confirmed | **Deviation.** go-redis blocks with a pool timeout. |
| Batch `then`/`catch`/`finally` callbacks live in a per-process `_hooks` dict (`queue/batch_database.py:36,114,189`). With a separate worker they never fire, and the entry leaks. | Render Farm | Confirmed | **Deviation.** Laravel for Go encodes the callbacks into the batch JSON (`queue/batch.go:216-260`); Laravel PHP serializes them with the batch (`Bus/PendingBatch.php:284`). |
| Chain `catch_fn` uses the same per-process map (`queue/chains.py:153`). | Render Farm | Confirmed | **Deviation.** |
| `ChannelHub.broadcast` awaits `send_json` for one socket at a time (`reverb/__init__.py:207-234`), so one slow client stalls the whole channel. There is no outbox. | Relay | Confirmed | **Deviation**, and it breaks Karu's own invariant: the implementation plan promises a "bounded outbox dropping slow consumers". |
| Ticks start in **every** process that boots the app, one-off commands included. | Pulse | Narrowed | **Partial deviation.** Laravel for Go also runs ticks in `serve` and `queue:work` by design (`ticks.go:68-95`), but not in one-off commands such as `schedule:run`. |
| A SQLite "database is locked" error in batch bookkeeping escapes `Worker.run` and kills the worker (`queue/worker.py`). | Render Farm | Reported | **Deviation.** Laravel catches errors per job. |
| The hub is single-node. | Kanban, Auction, Relay | Confirmed | **Inherited** from Laravel for Go's `reverb.go`. Laravel Reverb solves it with opt-in Redis pub/sub (`config/reverb.php:40`, `REVERB_SCALING_ENABLED`). |
| `on_one_server` takes its slot from each process's own clock. | Auction | Reported | **Inherited**; Laravel uses the same minute-slot design. |

**Why this dominates:** every one of these passes the in-process test tier. They only
appeared because the integration tests spawned two real processes. Karu's contract suites
(`karu.testing.contracts`) run one `App` at a time, so they cannot catch them.

### B. No broadcasting layer on top of the hub

The direct consequences:
- Kanban F1: broadcasts only reach sockets on the same node.
- Kanban F2: there is no way to exclude the sender. `exclude=` needs the socket object
  itself (`reverb/__init__.py:108`), and an HTTP handler does not have it.
- Kanban F3 and Auction #9: the WebSocket handshake runs no session or auth middleware, so
  each app decrypts cookies by hand.
- Kanban F4 and Relay #7–8: there is no broadcast fake and no WebSocket test client.
- Relay #6: the envelope is fixed and there is no `socket_id`.

Laravel for Go has all of this in `broadcast/`:
- events declare their channels with `BroadcastOn()`;
- broadcasts are queued with retry by default;
- `ToOthers` excludes the sender;
- channel authorization goes through ordinary HTTP routes;
- the HTTP publisher talks to a separate Reverb server (`broadcast/connection.go:72`);
- `broadcasttest` provides a fake.

**Status:** deviation. Karu ported the transport layer and left out the application layer
above it.

Relay built a working multi-node bridge as an app-level `Package`. It uses a Lua
`INCR`+`XADD`+`PUBLISH` for gap-free ordering, an encrypted wire format, a bounded per-socket
outbox, resume from `last_seq`, and presence with time-to-live (TTL) expiry. Measured on 3
nodes:
- bridge fan-out at **p50 ≈ 1 ms**;
- cross-node round trip at **p50 ≈ 10 ms** when idle;
- a node killed with `kill -9` drops out of presence after **2.15 s**.

This proves the existing extension points (`Package`, `builder`, `Tick`, lifespan) are
*almost* enough. The gaps are in section C.

### C. Fail-fast and lifecycle gaps

- **Package env errors are dropped (confirmed by direct reproduction).**
  - `WORKERS=four` read through `r.env.int_()` inside `Package.register` boots without
    error and silently uses the default.
  - Cause: `app.py:51` drains `env.errors` *before* packages run (`app.py:56-62`).
  - This defeats Karu's headline fail-fast promise for every package-owned setting.
  - **Deviation.**
- **No startup hook.** A `Tick` first runs one full interval after boot, so warm-up and
  subscriptions need hacks (Relay #4). **Deviation.**
- **`on_shutdown` hooks run outside any `UnitScope`** and are discarded after the first stop
  (Relay #5). **Deviation.**
- **Missing `Registrar` declarations.**
  - There is no hook to register **named rate limiters** at boot (Auction #6, Pulse #8).
  - `Registrar.listen` and `Options.listeners` cannot declare a **queued listener**
    (Auction #7, Pulse #7).
  - Queued listeners always use the default connection (Render Farm F3).
  - Laravel has `RateLimiter::for` in `boot()` and `ShouldQueue` listeners with `$connection`.
  - **Deviation.**
- **Config knobs missing from `.env`.**
  - The Redis session prefix is hard-coded to `karu_sess:` (`redis/stores.py:175`); confirmed.
  - The queue prefix cannot be set from env (Pulse #11).
  - Batches cannot be used with `QUEUE_DRIVER=redis` (Render Farm F4).

### D. Test/production divergence and test ergonomics

- **`after_commit` never fires under `RefreshDatabase`** (Relay #2). Narrowed: nested
  application transactions work, because of the `as_committed` path at `db/tx.py:126`. The
  bug is a callback registered while only the test transaction is open: it queues forever,
  whereas production with no open transaction runs it immediately. **Deviation**: Laravel
  runs these immediately in this case.
- **`cache.flexible()` background refresh is not awaited by `wait_background`** (Pulse #4),
  which makes tests flaky.
- **In-memory SQLite (`sqlite+aiosqlite:///:memory:`) cannot serve concurrent requests**
  (Auction #4): "cannot start a transaction within a transaction".
- **The test client lacks conveniences.**
  - Tests must juggle CSRF tokens, and there is no `acting_as()` (Kanban F8). Laravel skips
    CSRF in unit tests and provides `actingAs`/`ActingAs`.
  - `PrecognitionClient` has no `post_json` (Auction #11).
  - `travel(int)` raises a confusing `AttributeError` (Pulse #13).
- **Live-service tests fail instead of skipping.** In the framework's own suite, 17 tests fail
  with "connection refused" when Redis and Postgres are not on ports 56379 and 55432. A
  fresh clone looks broken.

### E. Typing and model paper cuts (each small, collectively constant)

- **`current_app()` is typed `App | None` or `Any | None`** (Kanban F10, Pulse #9), so every
  handler needs a narrowing step.
- **`Factory.state()` and `count()` return `Factory[M]`, not `Self`** (Auction #10).
- **`task.both` is inferred as `T | Awaitable[T]`** (Render Farm F9, Pulse #6).
- **`model.create(cls, {...})` ignores dataclass defaults for keys you omit** (Render Farm F8).
  Narrowed: this only happens with a dict (`model/hydrate.py:211`); passing an instance works.
- **Relationships to models imported under `TYPE_CHECKING` do not resolve** (Render Farm F7).
- **Timestamps come back as `str` on SQLite but `datetime` on Postgres** from the query
  builder (Auction #5).
- **`rowcount == -1` for multi-row Postgres upserts** (Pulse #3).
- **Morph aliases only resolve inside a scope**, even when `db=` is passed (Kanban F7).
- **`head` is both a Jinja global and a natural template variable**, which causes a 500
  (Kanban F9).

### F. Friction specific to AI agents

These were observed while the five agents worked, and they matter if Karu targets agent
users (it ships `.agents/skills/`):

- **Noisy CLI output.** The `security.trusted_proxies_wildcard` warning prints on **every**
  CLI command (confirmed). It pollutes agents' tool output and makes it harder to tell real
  errors apart.
- **Process-tree confusion.** `uv run` wraps the real process, so signals and PIDs point at
  the wrapper. One agent concluded wrongly that workers ignore SIGTERM. The docs should show
  `exec`-style or venv-python invocations for workers, and the integration test helpers
  should do the same.
- **Ambiguous HTTP outcomes.** "Why 403/409/redirect?" loops came from CSRF, `Accept` and
  Inertia-version headers (Kanban's friction ranking). A structured hint in test-mode error
  responses would cut these loops short, for example `X-Karu-Reason: csrf-token-mismatch`,
  which already exists as `X-CSRF-Error`.
- **Scope rules.** Anything outside a request (scripts, ticks, shutdown, morph resolution)
  needs an explicit scope or `db=`. The error messages do not say which helper to use.
- **Docs drift.** `query_into` is named wrongly in the docs (Pulse #13). `Registrar.problems`
  is undocumented, and `_ticks` and the JSON encoder are private but needed (Relay #9).
- **Agents over-claim causes.** Of the 15 claims re-checked, one was refuted and three
  overstated their scope. Builders were reliable about *symptoms* and less reliable about
  *causes*, so independent verification stayed necessary.

## Proposed fixes for the top issues (Python-first)

The fixes are ordered by impact per unit of effort. S, M and L are rough sizes.

### 1. Atomic rate limiting — S
Add an optional atomic primitive to the cache store protocol and use it in `RateLimiter.hit`:

```python
class AtomicCounterStore(Protocol):
    async def increment_window(self, key: str, *, ttl: float) -> tuple[int, float]:
        """Atomically add 1; set expiry only when the key is created. Returns (count, reset_at)."""
```

- **Redis:** one Lua script, or `INCR` plus `PEXPIRE key ms NX` in a single `MULTI`
  (Redis 7+). Use `PTTL` to compute `reset_at`.
- **Database store:** `INSERT … ON CONFLICT (key) DO UPDATE SET count = cache.count + 1
  RETURNING count, expires_at`.
- **Memory store:** an `asyncio.Lock` per store.
- Keep the CAS loop only as a fallback for stores without the primitive. Add jittered
  back-off to it, and never fall back to a blind `put`.
- **Contract test:** 500 concurrent `hit`s give exactly 500.

### 2. Bounded, blocking Redis pool — S
In `redis/connections.py`, build the client with:

```python
redis.asyncio.BlockingConnectionPool.from_url(url, max_connections=..., timeout=...)
```

- Add `REDIS_MAX_CONNECTIONS` (default 50) and `REDIS_POOL_TIMEOUT` (default 5 s) to
  `config.Redis`.
- Exhausting the pool then waits instead of returning a 500. Timeouts map to a typed
  `RedisPoolTimeout` error.

### 3. Durable batch and chain callbacks — M
Keep Karu's JSON-only, allowlisted serialization: never pickle and never import dynamically.
- **Callbacks must be registered jobs.** Either `then=NotifyDone(render_id=…)` or a
  `@queue.batch_callback("name")` function in the startup allowlist. Store them as
  `{"then": [{"job": "notify_done", "payload": {...}}]}` in the batch row (Postgres, SQLite)
  or hash (Redis).
- **Finalize exactly once with an atomic claim**, then *dispatch* the callbacks as jobs, so
  any worker can finish a batch:
  `UPDATE job_batches SET finished_at=:now WHERE id=:id AND finished_at IS NULL RETURNING …`
  (or `HSETNX` on Redis).
- **Fail fast:** passing a lambda or closure raises at dispatch with a clear message, instead
  of silently going process-local.
- Remove the `_hooks` dict, which also fixes the leak.
- Add a `RedisBatchStore` so `QUEUE_DRIVER=redis` supports batches (Render Farm F4).

### 4. `karu.broadcast` on top of the hub — L
A typed, per-`App` layer that fits Karu's driver pattern:

```python
class BroadcastsOn(Protocol):
    def broadcast_on(self) -> Sequence[Channel]: ...  # event opts in, like BroadcastOn()


class Broadcaster(Protocol):
    async def publish(
        self,
        channels: Sequence[Channel],
        event: str,
        data: Any,
        *,
        except_socket: str | None = None,
    ) -> None: ...
```

- **Drivers:**
  - `local`: today's `ChannelHub`;
  - `redis`: pub/sub fan-out, promoted from Relay's bridge;
  - `log` and `null`.
- **Wiring:** select the driver with `BROADCAST_DRIVER`. Fail fast if `workers > 1` with
  `local`; the implementation plan already promises this.
- **Event path:** the event dispatcher publishes any `BroadcastsOn` event after commit. It
  goes through the queue by default; `broadcast_now()` publishes synchronously.
- **`to_others()`:** a middleware reads `X-Socket-ID` into the `UnitScope`, a `ContextVar`
  field rather than a global. Publishing then excludes that socket id. The hub assigns
  string socket ids instead of relying on `id(ws)`.
- **Channel auth:** a `POST /broadcasting/auth` route through the **web** middleware stack, so
  sessions, CSRF and guards apply. Socket handshakes reuse the same authorizers, which fixes
  hand-rolled cookie decryption.
- **Hub backpressure:**
  - each socket gets a bounded `asyncio.Queue` outbox drained by one writer task;
  - `broadcast` uses `put_nowait`, so it is O(subscribers) and never awaits I/O;
  - on `QueueFull` the hub closes the socket with 4008, as Relay measured.
- **Testing:** `karu.testing.fake_broadcast()` with `assert_broadcast(EventCls,
  on=…)`, plus a `TestClient.websocket()` driver promoted from Relay's raw-ASGI conftest
  helper.

### 5. Fail-fast for package env — S
In `App.__init__`, drain `env.errors` **after** packages and `register` have run, not
before. Simplest approach: move the drain below `app.py:62`, or make `Env` append to a
shared error list that boot reads at the end. Add a regression test using Relay's repro.

### 6. Lifecycle hooks and tick placement — S/M
- **Startup:** `registrar.on_startup(fn)` runs inside an app `UnitScope` during lifespan
  startup, before the server accepts traffic.
- **Ticks:**
  - `Tick(..., run_on_start=True)`.
  - Ticks start only in `serve`, `queue:work` and commands that declare `with_ticks = True`,
    matching Laravel for Go's semantics. `schedule:run` and one-off commands do not run them.
- **Shutdown:** `on_shutdown` callbacks run inside a scope and are kept across lifespan
  restarts.
- **`Registrar` additions:**
  - `registrar.rate_limiter("api", lambda r: Limit.per_minute(60, key=…))`;
  - `registrar.listen(Event, handler, queued=True, connection=…, queue=…)`.

### 7. Test/production parity — M
- **`after_commit`:** when `tx.as_committed` and depth == 1, run (schedule) the callback
  immediately instead of queueing it.
- **`wait_background`:** register `flexible()` refreshes with the background tracker so
  `wait_background()` awaits them.
- **`TestClient` additions:**
  - `acting_as(user)`;
  - `without_middleware(VerifyCsrfToken)`, or a `csrf=False` option on the test client.
    Keep CSRF *on* by default, so security tests stay honest.
- **Multi-app contract harness:** `karu.testing.contracts.two_apps(shared_db=…,
  shared_redis=…)` runs the queue, batch, cache, lock, rate-limit and broadcast contracts
  with *two* `App` instances. This is the single change that would have caught all of
  section A.
- **Skip unreachable services:** in the framework's own suite, live-service fixtures should
  `pytest.skip` when the service cannot be reached, and say which env var to set.

### 8. Typing and model ergonomics — S
- `require_app()` becomes the documented accessor and is typed as `App`;
  `current_app()` stays `App | None`.
- `Factory.state/count/sequence -> Self`.
- `task.both` gets PEP 695 overloads: `async def both[A, B](a: Awaitable[A], b:
  Awaitable[B]) -> tuple[A, B]`.
- `dehydrate_insert`: when given a `Mapping`, fill missing keys from
  `dataclasses.fields(cls)` `default` and `default_factory`.
- Resolve relation targets lazily with `typing.get_type_hints(cls, globalns=module
  namespace)` at first use, which supports `TYPE_CHECKING` imports.
- Normalize query-builder timestamp columns to `datetime` on SQLite using the declared
  column type.
- Turn the `trusted_proxies` warning into a one-time `serve`-only warning; drop it from
  other CLI commands.

## Suggested order

1. **Quick wins (1–2 days):** #1, #2, #5, and the CLI-noise part of #8.
2. **Correctness under distribution:** #3 and the multi-app contract harness from #7.
   Land the harness first so it proves #1–#3.
3. **Real-time:** #4, with the hub outbox first since it is small and standalone, then the
   broadcaster, then the Redis driver.
4. **Ergonomics:** #6, the rest of #7, and the rest of #8.

## Appendix — finding index

| App | Findings | Highest severity items |
| --- | --- | --- |
| [Auction](auction/FINDINGS.md) | 13 | rate limiter, Redis pool |
| [Render Farm](renderfarm/FINDINGS.md) | 10 (F10 groups several small items) | batch/chain callbacks, worker crash on DB error (F5 refuted, see above) |
| [Kanban](kanban/FINDINGS.md) | 10 | node-local events, sender exclusion, WS auth |
| [Pulse](pulse/FINDINGS.md) | 13 | rate limiter, upsert rowcount, `flexible` tracking, ticks |
| [Relay](relay/FINDINGS.md) | 9 + multi-node proposal | package env errors, `after_commit` in tests, hub backpressure |
