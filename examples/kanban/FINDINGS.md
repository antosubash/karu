# FINDINGS — Kanban Live

Everything below was reproduced while building this app (`uv run pytest examples/kanban/tests`).
"How Laravel handles it" cites the read-only checkouts under `/home/user/laravel-ref/`
(`go` = laravel-go-framework, `php` = laravel-php, `reverb` = laravel-reverb) and says whether
Karu **deviates** (likely gap/regression), **matches** (inherited limitation) or Laravel has
**no equivalent**.

Severity: High = blocks a stated use case, Medium = needs a sizeable workaround, Low = papercut.

## F1 — Real-time events are node-local (no cross-node fan-out) — **High** (documented limitation)
- **Symptom:** with two uvicorn nodes, a card created through node A is delivered to sockets on A
  only; sockets on B receive nothing and presence rosters never include users connected to the
  other node.
- **Repro:** `tests/test_kanban_integration.py::test_websocket_presence_and_broadcast_are_node_local`
  (A and B real processes; `asyncio.wait_for(on_b.recv(), 1.0)` times out).
- **Cause:** `packages/karu/src/karu/reverb/__init__.py` `ChannelHub._channels` is a plain
  in-process dict; `docs/http-and-routing.md` defers "distributed multi-node Reverb" to v0.2.
- **Workaround:** none in-app (the Relay sample probes a Redis bridge). Board *state* is still
  consistent across nodes because it lives in Postgres + Redis.
- **How Laravel handles it:** deviates. PHP Reverb scales out through Redis pub/sub
  (`reverb/src/Servers/Reverb/Publishing/RedisClient.php`, wired in
  `reverb/src/Servers/Reverb/ReverbServerProvider.php`); Laravel for Go runs Reverb as its own
  server the app publishes to (`go/reverb.go`, `go/broadcast/broadcast.go`), so the web nodes
  stay stateless. Karu embeds the hub in each web process.

## F2 — No "exclude the sender" for HTTP-originated broadcasts — **Medium**
- **Symptom:** `ChannelHub.broadcast(..., exclude=ws)` needs the sender's *socket object*, which
  an HTTP handler never has.
- **Workaround:** `kanban/realtime.py` `BoardRealtime` keeps `socket_id → ws`; the client sends the
  id from the `hello` frame as `X-Socket-Id`; handlers pass it into the event
  (`kanban/handlers/common.py::sender_socket`).
- **How Laravel handles it:** deviates. `PendingBroadcast::toOthers()`
  (`php/src/Illuminate/Broadcasting/PendingBroadcast.php:50`) reads the `X-Socket-ID` header via
  `BroadcastManager`; Go has `broadcast.ToOthers(ctx)` / `ExceptSocket`
  (`go/broadcast/socket.go:34,44`).

## F3 — WebSocket handshakes run no session/auth middleware — **Medium**
- **Symptom:** `StartSession`/`EncryptCookies`/`Authenticate` are skipped, so `auth.user()` is
  `None` in WS handlers. I decrypt the `karu_session` cookie and read the store manually
  (`kanban/sessions.py::session_user_id`), re-implementing framework internals
  (`karu.cookie.decrypt`, `app._session_store`, the private `_user_id` session key).
- **Cause:** `packages/karu/src/karu/web/websocket.py::handle_websocket` (only `TrustHosts` runs).
- **How Laravel handles it:** deviates. Channel auth is a normal HTTP request through the `web`
  middleware group (`php/src/Illuminate/Broadcasting/BroadcastController.php:17`), so session and
  guards apply; the socket itself only carries a signed token.

## F4 — No WebSocket test client or broadcast fake — **Medium**
- **Symptom:** `TestClient` cannot open a WebSocket; `fake_*` helpers cover six subsystems but not
  Reverb. Tests had to start uvicorn in-process (`kanban/testing.py::live_app`) and log in over
  real HTTP to obtain a cookie.
- **How Laravel handles it:** deviates. PHP `FakePendingBroadcast.php`; Go `broadcasttest/` and
  `Broadcaster.Fake` (`go/broadcast/broadcast.go:301`).

## F5 — `SESSION_DRIVER=redis` hard-codes the `karu_sess:` key prefix and needs an App-bound client — **Low/Medium**
- **Symptom:** the prefix cannot be set from config; a custom `RedisSessionStore(prefix=...)`
  needs a Redis client, but `Options` is built before the `App`/event loop exists, so a lazy
  wrapper is mandatory (`kanban/sessions.py::LazyRedisSessionStore`).
- **Cause:** `packages/karu/src/karu/session/_resolve.py` (`RedisSessionStore(app.redis.from_(...))`
  with default prefix).
- **How Laravel handles it:** deviates. `session.connection` + `session.prefix` are config values
  applied by `php/src/Illuminate/Session/SessionManager.php:144-147`. Go has no Redis session
  store.

## F6 — `StartSession` probes the store signature with `except TypeError` — **Low**
- **Symptom:** `RedisSessionStore.write(...)` takes no `ip_address`/`user_agent`, so every request
  first raises `TypeError`, is caught, then retried. A genuine `TypeError` inside any store's
  `write` is silently retried once instead of surfacing.
- **Cause:** `packages/karu/src/karu/session/middleware.py:225-236` vs
  `packages/karu/src/karu/redis/stores.py:197-203` (verified with `inspect.signature`).
- **Workaround:** my wrapper accepts and discards the extra kwargs.
- **How Laravel handles it:** no equivalent — the handler interface is fixed
  (`write($id, $data)`), metadata is stored by the database handler itself.

## F7 — Morph aliases only resolve inside an active `UnitScope`, even with `db=` — **Low**
- **Repro:** `model.query(Comment, db=client.app.db).with_("commentable").get()` outside a scope →
  `ValueError: Unknown morph alias 'card'; register it via Options.morphs.`; inside
  `async with client.scope():` it works.
- **Cause:** `model/_rel_resolve.py::morph_alias_to_class` → `resolve_morph_map(None)` reads the
  scope's app. The explicit `db=` argument gives no route to the app's map.
- **How Laravel handles it:** matches in spirit. PHP uses a global static
  `Relation::$morphMap` (`php/src/Illuminate/Database/Eloquent/Relations/Relation.php:82`);
  Go registers `Options.Morphs` (`go/model/morph.go`). Karu's zero-global-state rule makes the scope
  requirement unavoidable, but the error should mention `client.scope()`.

## F8 — Test ergonomics: CSRF token juggling and no `acting_as` — **Medium (DX)**
- **Symptom:** every state-changing test request must first GET a page, copy `XSRF-TOKEN` from the
  cookie jar into `X-XSRF-TOKEN`, and add `Accept: text/html` to get redirect/flash behaviour
  (`kanban/testing.py::login`, `csrf_headers`, `HTML`). Data setup needs `client.scope()` or
  explicit `db=` everywhere; Inertia XHR without `X-Inertia-Version` yields an empty `409`
  (use `client.inertia_headers()`).
- **How Laravel handles it:** deviates. PHP skips CSRF when running unit tests
  (`php/src/Illuminate/Foundation/Http/Middleware/PreventRequestForgery.php:98,129`) and ships
  `actingAs` (`php/src/Illuminate/Foundation/Testing/Concerns/InteractsWithAuthentication.php:15`);
  Go's test client sends `Sec-Fetch-Site: same-origin` so no token is needed
  (`go/docs/testing.md:193`) and has `ActingAs` (`go/laraveltest/auth.go:22`). The 409 version
  behaviour itself matches Inertia's Laravel adapter.

## F9 — `head` is both a Jinja global function and a natural context key — **Low**
- **Repro:** layout with `{% if head %}{{ head.render() }}{% endif %}` rendered on a page that
  did not pass `head` → HTTP 500 `'function object' has no attribute 'render'` (the registered
  global `head()` is truthy).
- **Cause:** `packages/karu/src/karu/_boot_runtime.py:176` (`engine.register_function("head", ...)`).
- **Workaround:** pass `page_head`, use `{{ (page_head or head()).render() }}`.
- **How Laravel handles it:** no equivalent (Blade `@yield`/`@stack`, no shared global named `head`).

## F10 — `current_app()` is `App | None`; typing noise for every handler — **Low (DX)**
- `ty` reported 34 `missing-union-attribute` errors until all call sites used
  `require_app("kanban")` (`karu._internal.scope`/`karu.require_app`).
- **How Laravel handles it:** deviates. `app()` always returns the container
  (`php/src/Illuminate/Foundation/helpers.php:132`).

## Friction summary (where the time went)
1. **Scope rules** (F7, F8): anything outside a request (tests, seeders, sockets, morph map) needs
   an explicit `UnitScope`/`db=`; errors name the rule but not the fix.
2. **Real-time stack is a primitive hub** (F1–F4): presence, sender exclusion, auth and testing are
   all app-level work; Laravel/Go ship these.
3. **Test client ergonomics** (F8): CSRF/Accept/Inertia-version headers are the most common
   "why 403/409/redirect?" source.
4. **Config vs code split** (F5, F6): driver selection by env works, but customising a driver
   (prefix) falls off a cliff into hand-written lazy wrappers.
5. Docs were accurate; the `abort()`-returns-a-response and `Sometimes[T]` notes saved real bugs.

No bugs were found in: Redis cache/session sharing across nodes, `flexible()` SWR,
`memo()`, signed/temporary URLs (tamper/expiry), soft deletes, eager loading, morph relations,
CAS-style concurrency — each is exercised by a passing test.
