# Relay — Framework Findings

Every finding below was reproduced while building Relay; most have an executable repro in
`tests/` (named `test_finding_*`). Paths are relative to `packages/karu/src/karu/` unless
noted. Laravel references point into the read-only checkouts under `/home/user/laravel-ref/`
(`laravel-go-framework` = Laravel for Go, the direct baseline; `laravel-reverb`;
`laravel-php` = illuminate/*).

Legend: **Deviation** = Karu differs from Laravel (likely a bug or regression).
**Inherited** = Laravel has the same limitation. **No equivalent** = Laravel has nothing comparable.

---

## 1. Env parse errors raised inside `Package.register` are silently dropped — **High**

- **Symptom:** a package reading `r.env.int_("RELAY_OUTBOX_SIZE")` with `"lots"` boots fine and
  silently uses the default. Fail-fast boot is defeated for every package-owned setting.
- **Repro:** `tests/test_relay_boot.py::test_finding_env_errors_raised_inside_package_register_are_dropped`
  ```python
  class ReadsEnv:
      def register(self, r):
          r.env.int_("WORKERS", 4)


  App(Options(env=Env({"WORKERS": "four"}), packages=(ReadsEnv(),)))  # no StartupError
  ```
- **Cause:** `app.py:51` drains `self.env.errors` *before* packages run (`app.py:56`) and
  `register` (`app.py:58`); only `registrar.problems` is collected afterwards (`app.py:62`).
- **Workaround:** `relay/settings.py::parse_settings` snapshots `len(env.errors)`, moves new
  entries into `r.problems` (undocumented but public) and deletes them from `env.errors`.
- **How Laravel handles it:** Laravel for Go reads `env.Err()` *after* `register(...)` and joins
  it with package problems (`laravel-go-framework/laravel.go:935-941`). **Deviation** → move the
  `errors.extend(self.env.errors)` below package registration.

## 2. `after_commit=True` listeners never run under `RefreshDatabase` — **High (testing)**

- **Symptom:** in a `TestClient` + `refresh_database()` test, a request that opens no
  transaction dispatches an event; its `after_commit=True` listener never runs (not even at
  teardown). Our `MessagePosted → queue_webhooks` listener pushed nothing to `fake_queue()`.
- **Repro:** `tests/test_relay_api.py::test_finding_after_commit_listener_never_runs_under_refresh_database`
  (standalone check: same app without `refresh_database()` ⇒ listener runs once; with it ⇒ 0).
- **Cause:** `_internal/scope.py:156-162` defers to the *test* transaction whenever one is
  bound; `RefreshDatabase` sets `tx.as_committed = True` (`testing/refresh.py:86`) but
  `db/tx.py:126` only honours that flag when a *nested* level pops, so callbacks registered at
  the test transaction's own level are rolled back with it. Docs mention this for jobs only.
- **Workaround:** the outbound-webhook test uses a file-SQLite `TestClient` without
  `RefreshDatabase` (`committed_client` fixture).
- **How Laravel handles it:** the testing `DatabaseTransactionsManager` skips the
  test-wrapping transactions and fires after-commit callbacks at level 1
  (`laravel-php/src/Illuminate/Foundation/Testing/DatabaseTransactionsManager.php:49-62`).
  **Deviation** → in `after_commit()`, run immediately when the active tx is the test tx at depth 1.

## 3. `ChannelHub.broadcast` is head-of-line blocked by one slow socket; no outbox/backpressure — **High (real-time)**

- **Symptom:** a subscriber whose `send_json` stalls (full TCP window) blocks delivery to
  every other subscriber of the channel *and* the publisher's coroutine. Nothing ever drops it.
- **Repro:** `tests/test_relay_bridge_units.py::test_finding_channelhub_broadcast_is_head_of_line_blocked_by_slow_socket`.
- **Cause:** `reverb/__init__.py:207-231` awaits `ws.send_json(payload)` sequentially per
  subscriber (`:227`); there is no queue, limit, or timeout.
- **Workaround:** `relay/bridge/outbox.py::Connection` — subscribe a wrapper whose `send_json`
  only `put_nowait`s into a bounded `asyncio.Queue` drained by a writer task; on overflow it
  raises (the hub then prunes it) and the handler closes with **4008**. Verified end-to-end
  with a real 4 KiB-rcvbuf client: dropped with 4008 while a fast peer received all 800×16 KB.
  Note: test clients must disable permessage-deflate or highly-compressible payloads never
  create backpressure (cost us a debugging round).
- **How Laravel handles it:** Laravel for Go's Reverb gives every connection an outbox capped
  at 1024 messages and closes the connection as "too slow" when full, writing via a pool so
  "a slow connection never holds up the others"
  (`laravel-go-framework/internal/reverb/connection.go:18-20,101`, `internal/reverb/pool.go:17-25`).
  **Deviation (regression).**

## 4. No startup hook; `Tick` always waits one interval first — **Medium**

- **Symptom:** a package cannot start a long-lived task (pub/sub listener) when the App starts.
  `Registrar` has `on_shutdown` (`package.py:196`) but no `on_startup`; `Options` has no
  lifespan hook; `TickRunner._run_tick` sleeps *before* the first run (`task/ticks.py:101`).
- **Workaround:** the bridge starts lazily (`Bridge.ensure_started()` on first WS connect /
  publish) **and** a `Tick("relay.bridge.supervisor")` calls it every heartbeat, doubling as
  a restart supervisor for a dropped Redis subscription (`test_listener_restarts_after_failure`).
  The listener itself runs under `app.background()` so it is tracked and drained on shutdown.
- **How Laravel handles it:** Laravel PHP has `ServiceProvider::boot()` / `$app->booted()`;
  Laravel for Go's `Tick` has `Immediately`, `RunOnShutdown`, `Jitter` and `When(host)`
  (`laravel-go-framework/ticks.go:80-118`). **Deviation.**

## 5. `on_shutdown` hooks run outside any UnitScope and are discarded after the first stop — **Medium**

- **Symptom:** inside a hook `current_app()` is `None` (so `log.*`, `date.now()`'s clock,
  `services_of` fall back or fail); after `async with app:` exits once, re-entering the App
  (a second `TestClient`) never runs the hook again.
- **Repro:** `tests/test_relay_boot.py::test_finding_shutdown_hooks_run_unscoped_and_only_once`.
- **Cause:** `_boot_runtime.py:228-245` (`shutdown_runtime`) calls hooks with no `enter_unit`,
  then sets `app._shutdown_hooks = ()` (`:235`) permanently.
- **Workaround:** `Bridge.close()` opens `async with self._app.scope():` itself.
- **How Laravel handles it:** `$app->terminating()` callbacks run inside the container
  (`laravel-php/src/Illuminate/Foundation/Application.php:1450-1462`, `terminating()`/`terminate()`); Laravel for Go runs
  `RunOnShutdown` ticks with the process context. **Deviation.**

## 6. `karu.reverb` is single-process and its API blocks a clean multi-node layer — **Medium**

- **Symptom:** `members()`, `channels()`, `connection_count()` are local; the broadcast
  envelope is fixed to `{"channel","event","data"}` (`reverb/__init__.py:220`) — no message id,
  sequence or `socket_id`; `exclude=` takes socket objects, which cannot cross processes; the
  hub exposes no subscriber iteration, so a bridge must smuggle metadata through `data`.
- **Workaround:** `Envelope` objects are passed as `data`; our `Connection.send_json` detects
  them and renders `{channel,event,seq,node,ts,data}`. Exclusion uses a connection id carried
  in the envelope and resolved back to the local `Connection`.
- **How Laravel handles it:** Laravel for Go's Reverb is also one process
  (`internal/reverb/server.go:4`) — **Inherited**. Laravel Reverb scales horizontally by
  publishing every event to one Redis channel and re-dispatching locally
  (`laravel-reverb/src/Servers/Reverb/Publishing/RedisPubSubProvider.php`,
  `src/Protocols/Pusher/EventDispatcher.php:18-41`), carrying `socket_id` for exclusion, and
  answers presence/user-count questions by scatter-gather over pub/sub with a 10 s timeout
  (`src/Protocols/Pusher/MetricsHandler.php:159-190`). Reverb has no sequence numbers,
  history/resume, or TTL'd presence — a crashed node's members are never removed
  (`Channels/Concerns/InteractsWithPresenceChannels.php:66-90` only fires on unsubscribe).

## 7. No broadcasting subsystem (Broadcaster / channel registration / fake) — **Medium**

- **Symptom:** to authorize channels from a package we had to share the hub through
  `karu.builder(r, Bridge)`; there is no `r.channels(...)`, no "broadcast this event" contract,
  and no broadcast fake for tests.
- **How Laravel handles it:** Laravel for Go has `Registrar.Channels` (`package.go:233`),
  a broadcaster with reverb/log/discard connections (`broadcasting.go`) and `broadcasttest`;
  Laravel PHP has `BroadcastManager`, `ShouldBroadcast`, `RedisBroadcaster`
  (`src/Illuminate/Broadcasting/Broadcasters/RedisBroadcaster.php`). **Deviation (missing subsystem).**

## 8. `TestClient` cannot drive WebSockets — **Low/Medium**

- **Symptom:** WS handlers need either a live uvicorn (ports) or a hand-written ASGI driver.
- **Workaround:** `tests/conftest.py::AsgiWs` (≈80 lines) drives the WS route over raw ASGI;
  used to test three Apps sharing one `MemoryBroker` in-process.
- **How Laravel handles it:** no WS test client in Laravel PHP or Laravel for Go either
  (**Inherited**); Laravel for Go does offer `laraveltest.Client.Tick` to run a tick on demand
  (`laraveltest/tick.go:24`), which Karu lacks — we call `bridge.supervise()` directly.

## 9. Small DX gaps — **Low**

| Gap | Where | Laravel |
| --- | --- | --- |
| The fail-closed JSON encoder (refuses `Encrypted`/`SecretStr`) is only importable from `karu._internal.json` | `_internal/json.py:216` | Laravel exposes `Js::from` / `json_encode` + `Arrayable`; **No equivalent** of fail-closed, but public helpers exist |
| Registered ticks are not introspectable (`app._ticks`) | `_boot_phase5.py:157` | `App.Ticks()` (`laravel-go-framework/ticks.go:121`) — **Deviation** |
| `read_env()` → `find_root()` walks up to the *monorepo* `pyproject.toml`, silently reading the workspace `.env` for an app in a sub-directory | `config/env.py:149` | `Application::configure(basePath: ...)` is explicit — **Deviation**; workaround: `read_env(RELAY_ROOT)` in `bootstrap.py` |
| `Registrar.problems` is the only way for a package to report several config errors, but it is undocumented | `package.py:49` | Laravel for Go keeps `problems` private and packages return errors via the registrar API — **Deviation (docs)** |

---

## What multi-node reverb would need from the framework

Relay proves the extension points are *almost* enough: `builder` + services gave a per-App
singleton, `Tick` + `background` gave a supervised listener, `on_shutdown` gave graceful
leave. The friction was entirely in the gaps above. Concrete proposals:

1. **Lifecycle:** `Registrar.on_startup(fn)` (run inside `app.scope()` after lifespan
   startup), `Tick(immediately=True, run_on_shutdown=True, jitter=...)`, scoped and
   re-runnable shutdown hooks (findings 4, 5; mirrors Laravel-Go `ticks.go`).
2. **Outbox in the hub:** `ChannelHub(outbox_size=1024, on_slow=close(4008))` with a
   per-socket writer — exactly `relay/bridge/outbox.py`; Laravel-Go already does this.
3. **Pluggable fan-out backend:** `ChannelHub(backend=...)` where a backend implements
   `publish(channel, event, data, origin_socket_id) -> seq` and an async `listen()` stream; the
   hub stays the local delivery engine. Ship `LocalBackend` (today's behaviour) and
   `RedisBackend` using one Lua script for `INCR seq + XADD history + PUBLISH`
   (`relay/bridge/redis_transport.py`), which yields gap-free per-channel order for free —
   something Laravel Reverb's single `reverb` channel does not provide.
4. **Envelope metadata:** broadcast frames should carry `id`, `seq`, `node`, and use a
   stable `socket_id` string for `exclude=` (Pusher protocol does), instead of object identity.
5. **Resume protocol:** `subscribe(channel, ws, since_seq=N)` replaying from bounded history
   with a `gap` flag when history was trimmed; dedupe by seq at the socket.
6. **Distributed presence:** member entries with heartbeat timestamps + TTL in the backend,
   a reaper whose removal is atomic (`ZREM` return value) so exactly one node emits
   `member_removed` after a crash. Laravel Reverb's scatter-gather can't detect dead nodes.
7. **Wire security:** frames sealed with the app key and channel as AAD (cheap with
   `Encrypter(aad=...)`, which Laravel's Encrypter lacks) so a compromised Redis cannot inject
   or replay frames across channels.
8. **Registrar.channels(fn)** + `karu.testing` broadcast fake + a `TestClient.websocket()`
   helper, and `TestClient.tick(name)` (findings 7, 8).
9. **Node registry:** `reverb:nodes` command / health endpoint backed by the backend's
   heartbeat (Relay's `relay:nodes`).
