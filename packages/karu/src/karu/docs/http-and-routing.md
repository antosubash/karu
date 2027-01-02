# HTTP and Routing

## Requests and Responses (`karu.web`)

Handlers have the async signature `async def handler(request: Request) -> Response`, and returning anything else, such as a `dict`, is a `500` that says so. `router.fallback(handler)` answers unmatched `GET` and `HEAD` requests; register it inside a route group to run the group's middleware first, so that the page has the session and language. In a `web` group, a fallback isn't called for an API path or an image or other asset: Karu answers a plain `404`, so nothing runs without the group's access checks. Route handlers, WebSocket handlers, the fallback and middleware must be `async def`: a plain `def` is rejected at registration with a `TypeError` naming the handler (it would otherwise 500 on every request); a `lambda` that returns a non-awaitable fails the request with the same hint. A handler that *returns* an un-awaited coroutine (`return disk_download(...)` without `await`) fails with a `500` naming the missing `await`, and an `authorize(...)` that was never awaited fails the request closed (see *Policies* in [Validation and Security](validation-and-security.md)).

`request.disconnected` is an `asyncio.Event` set when the client goes away (read it in long-running handlers and SSE generators, e.g. `while not request.disconnected.is_set(): ...`).

Response builders exported by `karu.web`:

- `text(content, *, status=200, headers=None)` (`text/plain`), `html(content, *, status=200, headers=None)` (`text/html`), and `json_response(data, *, status=200, headers=None)` (`application/json`)
- `created(data=None, *, location=None, headers=None)`
- `no_content(*, headers=None)`
- `file(path, *, media_type=None, headers=None)`
- `download(path, filename=None, *, media_type=None, headers=None)`
- `redirect(url, *, status=302, headers=None)` / `redirect_route(...)` / `back(request, fallback="/", *, status=302)`
- `is_safe_redirect(target, *, allowed_host=None, allowed_scheme=None)`
- `stream(...)` / `json_stream(...)`
- **Server-Sent Events (SSE):** `event_stream(gen, *, status=200, headers=None)` with `SSEEvent(data=..., event=None, id=None, retry=None, comment=None)` (sets `Cache-Control: no-cache` and `X-Accel-Buffering: no`). An event with only a `comment`, `id` or `retry` is sent without `data`, so a keep-alive `SSEEvent(comment="ping")` doesn't reach the browser's `onmessage`. Who may read the stream is checked only when it starts. A logout or a lost right doesn't end it, and `auth.user()` stays the user it started with. So read what the user may see from the database again in the loop, and end the stream after a while: the browser then connects again by itself, and is checked again.

Error helpers:

- `abort(status, detail=None, *, reason=None)` raise an `HttpError`, so the handler always stops and the error goes through `Errors(render=...)` and the default renderer like any raised error. `return abort(...)` still type-checks (`NoReturn`). `fail(exc)` raises `exc`.
- `HttpError(detail=None, *, status_code=None, headers=None, reason=None)` — subclass it or pass `reason=` for a per-instance `X-Karu-Reason` code.
- `Errors` and `render_error` customize error rendering (see *Error rendering* below).

Per-route body/upload limits use `Limits`:

```python
from karu.web import Limits

upload_limits = Limits(body=1024 * 1024, uploads=20 * 1024 * 1024, max_files=10, max_fields=100)
```

A JSON body may have 200,000 values, counting those inside lists and objects, such as 10,000 rows of 15 fields. More is answered with `413`, by `request.json()`, `all_input()`, `input()` and `validate()`. For a bulk endpoint, raise it with `Limits(max_values=...)`, and remember that reading a large body holds up other requests of that worker meanwhile.

A route's limits replace the global ones (`SERVER_MAX_BODY_BYTES`, `SERVER_MAX_UPLOAD_BYTES`), so they can be higher or lower. Middleware in the global stack that reads the whole body runs before the route is known, and is held to the global limit.

### Error rendering

`Options(errors=Errors(ignore=(), report=None, render=None))`:

- `report(exc, request)` (sync or async) replaces the default reporter for errors that are reported: unexpected exceptions and `HttpError`s with status >= 500, unless `isinstance(exc, ignore)`. When both packages and the app set `report`, all of them run, each isolated so a broken reporter does not hide the others. It also gets errors raised while a response is sent: a file that is missing answers with a normal `500`, and an exception inside a `stream()` or `event_stream()` generator cuts the response off.
- `render(request, exc) -> Response | None` (sync or async; if it raises, that error is reported and later renderers or the default renderer answer) runs for **every** error turned into a response: raised `HttpError`s and `abort()`, validation errors, CSRF failures, router `404`/`405`, errors from route/stack/global middleware, and unexpected exceptions. When packages and the app both set `render`, the app's hook is asked first, then the packages' in registration order, until one returns a `Response`. Return a `Response` to take over or `None` to fall back to the next renderer or the default renderer (return `None` for `ValidationError` on browser forms to keep the flash-and-redirect behaviour). `exc.reason` is the error's own code (class attribute or `HttpError(..., reason=)`); `request.reason` is the first reason recorded for the request (what `X-Karu-Reason` will show). Copy `exc.headers` (`Allow`, `Retry-After`, `X-RateLimit-*`, `X-CSRF-Error`) onto your response.
- Default shapes: JSON clients get `{"message": detail}` (`{"message", "errors": {field: [msgs]}}` for `422`; in debug, unexpected exceptions add `"exception"`); browser form `422`s flash errors/old input and redirect back (`303`); other HTML requests get a small page in the look of your brand, with a link to `/` if the app has a route there, or the debug page (traceback with library frames folded, scrubbed headers) for unexpected exceptions and `5xx` when `APP_DEBUG=true`. A `TooManyAttemptsError` with a `field`, such as a login lockout, goes back to the form like a `422` when the request submitted something.
- **HTML error views:** for HTML requests Karu renders `errors/<status>.html` (then `errors/<N>xx.html`, e.g. `errors/4xx.html`) from your views directory when it exists, with `status`, `message`, `reason`, `retry_url` (on a `419` or `429`, the page to link as "Try again", or `None`) and `exception` (the `HttpError`, or `None` for unexpected exceptions so nothing internal leaks). Unexpected exceptions and `5xx` in debug still show the debug page. A view that fails to render falls back to the built-in page. A package shows its own on its routes with `router.error_views("billing").group(...)`: `billing::errors/<status>` and `billing::errors/<N>xx`, from the folder it added with `r.views("billing", ...)`, then come before the app's.

An envelope for a JSON API:

```python
from karu.errors import HttpError
from karu.web import Errors, Request, Response, json_response


def render(request: Request, exc: BaseException) -> Response | None:
    if not isinstance(exc, HttpError) or not request.expects_json():
        return None
    body = {"error": {"status": exc.status_code, "code": exc.reason, "message": exc.detail}}
    return json_response(body, status=exc.status_code, headers=exc.headers)


errors = Errors(render=render)  # Options(errors=errors)
```

`karu.web` also exports `ASGIReceive`, `ASGISend`, `BoundedReceive`, `InputTransform`, `Kernel`, `LifecycleHook`, `Proxies`, `Request`, `Response`, `StreamFactory`, `FORWARDED_HEADERS`, `SECRET_HEADERS`, `ip_network`, `parse_proxies`, `public_asset_handler`, and `scrub_headers`.

> **Note:** HTTP errors (`HttpError`, `NotFoundError`, `ForbiddenError`, …) are public from `karu.web` and `karu.errors` (which also exports `KaruError`, `StartupError`, `ScopeError`); never import `karu._internal.*`. Use `abort()` or raise an `HttpError` subclass in handlers. The fields of `Response` are passed by name, such as `Response(body=xml, media_type="application/xml")`. `request.path_int(name)` raises `NotFoundError` (HTTP `404`) when a path segment is not a 64-bit integer. `request.query_int("page", 1)` reads a query parameter the same way, with a default when it is absent or empty, and answers `400` for anything else. The paginators answer `400` (`InvalidPageError`) for a page below 1 or past what the database can count, and `InvalidCursorError` for a made-up cursor. A path or query with a NUL character (`%00`), which PostgreSQL text can't hold, answers `400` before global middleware and routing, so that response has only the `X-Frame-Options` and `X-Content-Type-Options` security headers (no CSP, `Referrer-Policy`, HSTS or CORS headers). The health and readiness probes answer first and ignore the query. A WebSocket handshake with one never reaches its handler: it is closed with `1008`, or with `1000` as usual when its path matches no route. Unmatched `404` responses and errors raised in global middleware (such as `400` from `TrustHosts`) invoke `Errors.render` outside `stacks.web`, so `auth_user()` is `None` and CSRF/session template helpers return empty strings on those responses. `HandleCORS` returns preflight and rejected CORS responses directly without calling `Errors.render`.

## Routing (`karu.routing`)

Register routes on `Router` inside your `web`, `api`, or `bare` route hooks:

```python
from karu.routing import Router
from karu.web import Limits, Request, Response, json_response


def api_routes(r: Router) -> None:
    def register_v1(v1: Router) -> None:
        v1.get("/health", health_handler).name("health")
        v1.post("/uploads", upload_handler).limits(Limits(uploads=10 * 1024 * 1024))
        v1.resource("posts", PostsController, only=["index", "show", "store", "update", "destroy"])
        v1.singleton("profile", ProfileController, except_=["destroy"])

    r.prefix("/v1").name("api.v1.").group(register_v1)
```

Key `Router` methods:

- **HTTP verbs:** `match(methods, uri, handler)`, `get`, `post`, `put`, `patch`, `delete`, `options`, `any`.
- **Route parameters:** `{id}`, typed (`{id:int}`, also `str`, `float`, `bool`, `uuid`, `alpha`, `slug`), optional at the end (`{page?}`), and `{path:path}` as the last segment for the rest of the URL, slashes included.
- **WebSockets:** `websocket(uri, handler)` registers an ASGI WebSocket route matched under the synthetic `"WEBSOCKET"` method (`WEBSOCKET_METHOD`, kept separate from `_ALL_METHODS`, so `any()` never matches WebSockets). Handlers receive a `KaruWebSocket` (`WebSocket`) with `app`, `path_params`, `path_value(name)`, `ip`, `is_secure`, and `host`, running inside a `UnitScope`. HTTP `Response`-returning middleware does not run on WebSocket handshakes; `TrustHosts` host validation (from global, stack, and route middleware, closing with `1008` on untrusted `Host`) and `route.timeout` (closing with `1001` on timeout) are enforced, and untrusted forwarded headers are stripped from `ws.headers`. Browser handshakes are checked against their `Origin` (cross-site WebSocket hijacking, Reverb's `allowed_origins`): same-origin, the `APP_URL` origin, `BROADCAST_ALLOWED_ORIGINS` (comma-separated, `*` allows any), and `CORS_ALLOWED_ORIGINS` (only when `CORSConfig.allow_credentials=True`) are accepted; any other or duplicate `Origin` header is closed with `1008` before the handler runs (close reason `websocket-origin-not-allowed` in debug/testing; a `websocket.untrusted_origin` warning is logged, at most once a minute). Handshakes without an `Origin` header (non-browser clients) are allowed. Run session/auth middleware for a socket with `await karu.reverb.authenticate_websocket(ws)` (or use `karu.reverb.serve(ws)`), see [Realtime](#realtime-reverb-hub-and-broadcasting-karureverb-karubroadcast). For realtime Inertia prop updates over Reverb, use `karu.inertia.live()` and `karu.inertia.broadcast_live()` (see [Frontend and Inertia](frontend-and-inertia.md)).
- **Shortcuts:** `redirect(uri, target, status=302)`, `permanent_redirect(uri, target)`, `view(uri, template, data=None)`, `inertia(uri, component, props=None)`, `fallback(handler)`.
- **Grouping & metadata:** `prefix(value)`, `name(value)`, `domain(value)`, `stack(value)`, `middleware(*items)`, `without(*items)`, `limits(value)`, `timeout(seconds)`, `where(param, constraint)`, `json_only(flag=True)`, `error_views(namespace)` (see [Error rendering](#error-rendering)), `precognitive(flag=True)`, `shareable(flag=True)` (see [Pages that caches can share](#pages-that-caches-can-share)) (the returned `RouteGroup` supports both `.group(fn)` for nested blocks and direct verb/shortcut chaining: `.get()`, `.post()`, `.put()`, `.patch()`, `.delete()`, `.options()`, `.any()`, `.match()`, `.websocket()`, `.view()`, `.inertia()`). Individual `Route` definitions also support `.where_number(param)`, `.where_alpha(param)`, `.where_uuid(param)`, and `.openapi(...)`. Inline typed path parameters (`{id:int}`, `{slug:slug}`, `{token:uuid}`, `{flag:bool}`, `{price:float}`, `{code:alpha}`, `{name:str}`, optional `{page:int?}`) enforce matching constraints and feed OpenAPI schema generation.
- **Skipping middleware:** `without(X)` on a route or group takes a class, instance or function and skips it in the middleware stack and in the enclosing groups. The route's own `.middleware(...)` always runs, so `.without(Throttle).middleware(Throttle(5, 60))` replaces an inherited limit.
- **Trailing slashes:** `/posts` and `/posts/` are the same path, and both reach the same route.
- **Conflicts:** two routes that could answer the same URL with neither more specific than the other stop the app at startup. A typed parameter or a `where()` pattern (not a function) that refuses the other route's fixed segment settles it, so `/{locale}/search` and `/editor/{id:int}` can live together.
- **JSON errors:** every route under the API prefix gets JSON errors, whichever hook registered it. `json_only(False)` turns that off for a route, `json_only()` turns it on elsewhere.
- **Resources:** `resource(name, target, *, only=None, except_=None, middleware=None, parameter=None)` and `singleton(...)`. A group has both too, as in `router.prefix("/teams/{team}").resource(...)`. The target needs a handler for every action, unless `only=` or `except_=` (one of the two) leaves some out. A missing handler raises `ValueError`, and so does a name that is no action in `only=`, `except_=`, `middleware=` or a mapping target, or no resource segment in a `parameter=` mapping.
- **Inspection & validation:** `router.routes` (property returning `tuple[Route, ...]`), `compile(health_path="/up")`, plus helpers `register_resource`, `register_singleton`, `compile_router`, `validate_routes`, `singularize`.
- **Liveness and readiness probes (`Routes`):** `Routes(health="/up")` (default) serves a lightweight `200 "ok"` liveness response on `GET`/`HEAD` before middleware; set `health=None` to disable. The probes are fixed paths, so they win over a route with a parameter such as `/{slug}`; a route for the path itself stops the app at startup. Opt into a readiness probe with `Routes(ready="/ready")`: it returns `503 {"status": "shutting_down", "checks": {}}` while `app.stop_event` is set and the server still listens (Uvicorn closes its port first), otherwise runs short-timeout reachability checks against configured `db` (`SELECT 1`) and `redis` (`PING`) connections and that every migration has run, returning `200 {"status": "ok", "checks": {...}}` or `503 {"status": "degraded", "checks": {...}}` without leaking raw error details.

## OpenAPI 3.1 (`karu.openapi`)

Enable automatic OpenAPI 3.1 schema generation and interactive docs by passing `OpenAPIConfig` (exported from `karu` and `karu.openapi`) to `Options(openapi=...)`, or by setting `OPENAPI_ENABLED=true` in `.env` when `Options.openapi` is omitted (other OpenAPI options live on `OpenAPIConfig`):

```python
from karu import App, OpenAPIConfig, Options, Routes

app = App(
    Options(
        routes=Routes(api=api_routes),
        openapi=OpenAPIConfig(
            title="Billing API",
            version="1.0.0",
            swagger_path="/docs",
            scalar_path="/scalar",
        ),
    )
)
```

- Mounts `/openapi.json` (customizable via `spec_path`) and optional Swagger UI / Scalar docs (`swagger_path="/docs"`, `scalar_path="/scalar"`; set either to `None` to disable).
- Introspects inline typed path parameters (`{id:int}`, `{token:uuid}`, etc.), Pydantic request schemas, route and stack middleware, and per-route `.openapi(summary=..., tags=..., query=..., request_body=..., response=..., response_status=..., responses=..., include_in_schema=...)` metadata.

**What is read from the handler.** The source is read, never run, also in the functions of your app that the handler calls, a few calls deep:

- the models given to `request.validate()`, `request.validate_query()` and `validate_request()`. On `GET` and `DELETE`, the fields of a `validate()` model are query parameters. When a model can't be told from the source, building the document warns; declare it with `query=` or `request_body=`.
- the status of the returned response: `201` for `created()`, `204` for `no_content()`, or the `status=` you give as a number. Declare any other with `response_status=`.
- the query parameter in `cursor_paginate(..., cursor=request.query_params.get("cursor"))`.
- the errors it raises: `abort()`, `raise` of an `HttpError`, `authorize()` (`403`), `cursor_paginate()` (`400`), and `from_route()`, `from_key()`, `find_or_fail()`, `first_or_fail()` and `get_one()` (`404`).

Karu also lists `404` for a path with parameters, `422` for validated input, `401` and `403` for authentication middleware, and `429` for `Throttle`. Errors have the schema `KaruError` (`{"message": ...}`) or, for `422`, `KaruValidationError` (`message` and `errors`). With your own `Errors(render=...)` they are listed without a schema. Declare others with `responses={409: None}`.

**What you declare.** A handler returns a `Response`, so its JSON has no type that Karu could read. Declare it, and the status that the handler returns still applies:

```python
router.get("/entries", index).openapi(response=CursorPaginator[Entry], query={"per_page": int})
router.post("/entries", store).openapi(response=Entry)  # documented as 201 with created()
```

`Paginator[T]`, `SimplePaginator[T]` and `CursorPaginator[T]` are described as the JSON they write. Name the other query parameters that you read yourself in a `query=` mapping: they are added to those of the model you validate.

**Response bodies.** A handler returns a `Response`, which doesn't say what is in it, so unless you declare a model, such as with `.openapi(response=Model)`, a success response is listed without a body and a generated client has no type for it. A route that answers with `ai.chat()` needs nothing declared: its request body and its event stream are described.

**Names.** The `operationId` is the route's name (`api.v1.entries.store` becomes `api_v1_entries_store`), and generated clients use it for their function names. The default tag is the part before the action in the name (`entries`), or the first path segment after `api` and the version. Summaries and descriptions come from docstrings. `servers` defaults to `APP_URL` when set; pass `servers` on `OpenAPIConfig` to list other or additional hosts.

- Request bodies with an `UploadedFile` field are documented as `multipart/form-data`. Response schemas use the keys that `json_response()` sends: field names, not aliases, plus computed fields.
- The document is built on the first request and kept. Routes that share a method and path but differ by domain can't both appear, so the first one is used and a warning names the path.
- The docs pages load Swagger UI and Scalar from jsDelivr, pinned to one version with an integrity hash. Both follow a dark system. Scalar's developer tools, agent, client button and telemetry are turned off.
- Export the spec offline from the CLI with `python main.py openapi:export -o openapi.json`.

## Realtime: Reverb hub and Broadcasting (`karu.reverb`, `karu.broadcast`)

> For a full walkthrough of WebSockets, channel authorizers, custom `on_message` handlers, presence, message history/resume, access revocation, and testing, see the dedicated [Realtime, WebSockets & Broadcasting](realtime.md) guide.

Every `App` owns one in-process hub at `app.reverb` (`ChannelHub`) and one `app.broadcaster`. The hub delivers to sockets in *this* process; `BROADCAST_DRIVER` decides how a broadcast reaches every process.

**Hub (`karu.reverb`).** `ChannelHub(outbox_size=1024)` (`BROADCAST_OUTBOX_SIZE`): `authorize(pattern, fn)`, `can_subscribe(channel, requester)`, `connect(ws) -> Connection`, `socket_id(ws)`, `connection(ws | socket_id)`, `subscribe(channel, ws, member=None)`, `await join(channel, ws, member) -> roster`, `unsubscribe`, `disconnect`, `broadcast(channel, event, data, *, exclude=None, except_socket=None, seq=None) -> int`, `send(ws, event, data)`, `await flush()` (also settles pending presence updates), `members(channel)` (sockets on *this node* only), `await roster(channel)` (cluster-wide when the driver attaches a presence backend), `channels`, `connection_count`. The broadcast driver may attach `hub.presence` (`PresenceBackend`) and `hub.history` (`HistoryBackend`); see *Presence across nodes* and *History and resume* below. Each socket gets a `Connection` with a crypto-random Pusher-style `socket_id` (`"1234.5678"`, `generate_socket_id()` / `is_valid_socket_id()`) and a bounded outbox drained by its own writer task: `broadcast` only `put_nowait`s (returns how many sockets the frame was *queued* for, never awaits socket I/O), so one stalled client cannot delay others. A socket whose outbox is full is dropped and closed with **4008** (`SLOW_CONSUMER_CLOSE`; the server queues the close frame behind the stalled TCP buffer, so the client only observes it once it reads again, and permessage-deflate can keep highly compressible test payloads from ever overflowing the outbox); a socket whose send fails is pruned. Frames are `{"channel", "event", "data"}`, plus `"seq"` when history is enabled, and `"spread"` on a channel with more than 20 subscribers on this server process: the milliseconds over which clients should spread requests they make in response. In tests call `await hub.flush()` before asserting on fake sockets. Authorizers: `fn(requester, **params)` for patterns like `"private-orders.{id}"` (sync or async; a parameter goes to the argument of the same name, the others by position; return `bool` or, for presence, a mapping with `id`/`user_id` and `info`); `private-`/`presence-` channels fail closed without one. A pattern without these prefixes works too: a public channel that matches an authorizer asks it, and one that matches none is open to everyone. Use `karu.auth.user()` inside an authorizer — the requester is the WebSocket on the socket path and the `Request` on `POST /broadcasting/auth`. Register them per App with `r.channel(pattern, fn)` in a `Registrar` (or `app.reverb.authorize`).

**Socket protocol (`karu.reverb.serve`).** `r.websocket("/ws", lambda ws: serve(ws))` — put the route inside the same middleware group as your pages (e.g. `EncryptCookies()`, `StartSession(...)`), or run a standalone Reverb WebSocket server via `reverb:start [--host=<host>] [--port=<port>] [--path=<ws_path>]` (defaults: `SERVER_HOST`, port `8080`, path `/ws`; use `BROADCAST_DRIVER=redis` so that broadcasts from your web and worker processes reach it):

1. With `authenticate=True` (default) `authenticate_websocket(ws)` runs the route's web/route middleware as a `GET` over the handshake headers, so cookies, the session and auth middleware apply; if no middleware bound a user but the session carries one, `Options.users` resolves it. `auth.user()` then works in the handler and in authorizers.
2. The server sends `{"event": "karu:connection_established", "data": {"socket_id": "..."}}`. Clients send that id back as the `X-Socket-ID` header on HTTP requests.
3. Client frames: `{"event": "karu:subscribe", "data": {"channel", "auth"?, "channel_data"?, "since_seq"?}}`, `karu:unsubscribe`, `karu:ping` (→ `karu:pong`); anything else goes to `serve(ws, on_message=fn)` or gets `karu:error`; a binary frame closes the socket with `1003`. `serve()` reads at most `max_frames_per_second` (20) frames a second after a burst of ten seconds' worth, and more slowly beyond that, so no frame is lost. Replies: `karu_internal:subscription_succeeded` (presence: `{"presence": {"ids", "hash", "count"}}` — the cluster-wide roster; with history also `"seq"`, the channel's latest sequence number), `karu:subscription_error` (`403`), `karu_internal:resume_failed` (see below), and for presence peers `karu_internal:member_added` / `karu_internal:member_removed`. `on_message(conn, message)` gets `message["event"]` and `message["data"]` as the client sent them: any JSON value, or nothing. Validate it, for example with `await validate(Typing, message.get("data"))` from `karu.validation`, and check that the socket may use the channel it names (`channel in conn.channels`). Invalid data and errors such as `ForbiddenError` are answered with `karu:error` (`{"status", "message"}`); any other exception is reported and answered with status `500`. The socket stays open. Channel names allow 1-200 of ASCII letters, digits and `_ - = @ , . ;` (no `:`).

**Channel auth route.** Call `karu.broadcast.routes(router)` inside your web middleware group to register `POST /broadcasting/auth` (name `broadcasting.auth`); session, auth and CSRF middleware apply as for any route. Input (form or JSON): `socket_id`, `channel_name`. It runs the hub authorizers and returns `{"auth": "<token>"}` (+ `channel_data` for presence): an HMAC-SHA256 over the socket id, the channel, the presence data, the user and the time, keyed by an HKDF subkey of `APP_KEY` (rotation-aware). Send it as `auth` in `karu:subscribe`; the socket verifies it without needing the session. A token is valid for five minutes, on that socket only. `400` for malformed input, `403` when unauthorized. If a channel authorizer *raises*, the route answers `500` (only a falsy result is `403`) and the normal error reporter logs it once with a note naming the channel.

**When a user loses access.** A socket is checked when it connects and when it subscribes, not again for each message. So end its access when the user loses theirs:

```python
from karu import broadcast


async def remove_member(room: Room, user: User) -> None:
    await room.remove(user)
    await broadcast.remove_from_channel(broadcast.PresenceChannel(f"room.{room.id}"), user)


async def block(user: User) -> None:
    await user.block()
    await broadcast.disconnect_user(user)  # closes all their sockets
```

- Both reach every server with `BROADCAST_DRIVER=redis`, and wait for the active transaction to commit. Make the change first, so that the user is refused when the client tries again. They raise if Redis can't be reached, so that you can try again, for example from a queue job. `user` is the object `auth.user()` returns, of the same class.
- `SessionGuard` disconnects the user after a logout, a new password (also one set with a reset link) and when someone else logs in to the same session. If you end a session in another way, such as `session.invalidate()`, store a password hash yourself, or delete an account, call `disconnect_user()` yourself.
- A disconnected socket is closed with `4001` (`ACCESS_ENDED_CLOSE`). All of the user's sockets are closed, on their other devices too. Clients should connect again, as `karuLive` does: a device that is still logged in is let in again. A user removed from a channel gets `karu:subscription_error` with status `403` for it.
- A server that lost its connection to Redis may have missed messages or the end of someone's access. Once it is back, it closes all its sockets with `4200` (`RECONNECT_CLOSE`), and clients connect again and load what they missed.
- A handler with its own protocol should subscribe soon after `authenticate_websocket()`: after five minutes the hub no longer trusts that check, and closes the socket.
- Keep the clocks of your servers synchronized: a channel token made before a logout is refused by its time.
- A session that expires doesn't close the socket that was opened with it.

**Broadcasting events (`karu.broadcast`).** An event opts in by defining `broadcast_on()` (protocol `BroadcastsOn`), returning channel names or `Channel("news")` / `PrivateChannel("orders.1")` / `PresenceChannel("room.1")`. Optional: `broadcast_as()` (event name, default class name), `broadcast_with()` (payload, default the event's JSON fields through the fail-closed encoder — `SecretStr` raises), `broadcast_when()`, class attributes `broadcast_queued = True` (publish from a `karu.broadcast.publish` queue job; otherwise it publishes synchronously), `broadcast_queue`, `broadcast_connection`. Dispatching it with `karu.event.dispatch(event)` broadcasts after the dispatcher's listeners and, inside a transaction, after commit. Faked or muted events do not broadcast.

What a broadcast announces has already happened, so one that can't be sent, for example because Redis is down, is reported to the error reporter and not raised: the request succeeds. With `broadcast_queued = True` a queue worker tries again, if the queue itself could be reached (a `database` queue doesn't need Redis). `await app.broadcaster.event(...)` with a queued event inside a transaction raises if it can't be queued, because the job is part of the transaction. `await app.broadcaster.publish_message(...)` raises.

```python
@dataclass
class CardMoved:
    board_id: int
    card_id: int

    def broadcast_on(self) -> list[Channel]:
        return [PrivateChannel(f"board.{self.board_id}")]


async def move(request: Request) -> Response:
    with broadcast.to_others():  # exclude the X-Socket-ID tab
        await event.dispatch(CardMoved(1, int(request.path_value("card"))))
    await broadcast.broadcast(CardMoved(1, 2), to_others=True)  # explicit form
    await broadcast.send("private-board.1", "board.refresh", {})  # ad-hoc message, now
    return json_response({"ok": True})
```

`socket_id()` returns the current socket id (the socket being served, or a valid `X-Socket-ID` header, stashed on the `UnitScope`; malformed values are ignored). `to_others()` / `to_others=True` capture it at dispatch time, so after-commit and queued broadcasts keep the exclusion. `app.broadcaster` offers `event(ev, except_socket=None)`, `publish(channels, event, data, except_socket=None)`, `publish_message(BroadcastMessage)`, `await members(channel)` (presence roster, cluster-wide with `redis`), `start()` / `stop()`.

**Drivers (`BROADCAST_DRIVER`).**

| Driver | Behaviour |
| --- | --- |
| `local` (default) | Delivers into this process's hub only. With `SERVER_WORKERS`/`WEB_CONCURRENCY` > 1, boot fails with `StartupError` when you set it or register a channel, and otherwise publishing and connecting a socket raise. Queued broadcasts on a shared queue (`redis`/`database`) are deferred in-process via `app.background` instead, since a worker cannot reach this process's sockets. A broadcast sent from a worker, the scheduler or a command reaches nobody, and logs a warning once. |
| `redis` | `PUBLISH`es each message on the `BROADCAST_PREFIX` pub/sub channel (Redis connection `BROADCAST_REDIS_CONNECTION`, default `default`); every node's listener (started on its first socket, `serve()`, or `await app.broadcaster.start()`; reconnects automatically; stopped at shutdown) delivers to its local hub, honouring `except_socket`. Queue workers and CLI processes only publish. Also makes presence cluster-wide and, with `BROADCAST_HISTORY`, sequences messages in Redis (below). |
| `log` | Logs `broadcast.published` with channels and event name. |
| `null` | Discards. |

Custom drivers implement `BroadcastDriver` (`name`, `async publish(message)`, and `async end_access(user, channel)`, which calls `hub.end_access(user, channel)` on the other servers) and should pass `karu.testing.contracts.contract_broadcast_driver` (plus `contract_broadcast_presence` / `contract_broadcast_history` when they attach those backends).

**Presence across nodes.** With `BROADCAST_DRIVER=redis` the driver attaches a `RedisPresence` backend to the hub, so presence is cluster-wide: `subscription_succeeded` rosters, `await app.broadcaster.members(channel)` (→ `hub.roster`, sorted by id) and `member_added` / `member_removed` include users connected to *any* node. Each subscribed socket owns one Redis entry (`<prefix>:presence:<channel>`, a ZSET scored by its last heartbeat from the App clock) and a per-member counter dedupes several sockets, tabs or nodes of the same user: `member_added` fires when a user's first socket joins (to everyone but that socket), `member_removed` when the last one leaves. Every node with sockets re-beats its entries every `BROADCAST_PRESENCE_HEARTBEAT` (default `10s`) and reaps entries older than `BROADCAST_PRESENCE_TTL` (default `30s`), so a crashed node's members disappear from rosters after the TTL and one surviving node (Lua-atomic removal) announces `member_removed`. Graceful shutdown leaves immediately. The `local` driver keeps the per-process roster (`hub.presence is None`). Tests: `await driver.presence.sweep()` runs one heartbeat/reap pass, `await driver.presence.abandon()` simulates a crash, and `client.travel(...)` moves the clock the TTL is measured with.

**History and resume.** Off by default (`BROADCAST_HISTORY=0`: frames carry no `seq`, no extra Redis work). With `BROADCAST_HISTORY=N` every non-protocol broadcast gets a per-channel `seq` that goes up by one, and the last `N` messages per channel are kept until `BROADCAST_HISTORY_TTL` after the last publish (default `24h`): in process memory for `local`, and for `redis` in a capped stream (`<prefix>:hist:<channel>`, counter `<prefix>:seq:<channel>`) written by one Lua script (`INCR` + `XADD` + `PUBLISH`), so sequence numbers are gap-free and ordered identically on every node, whichever node published. A channel's first `seq` is the current time in milliseconds, so numbers are never reused after a restart or an expiry. Every subscribe replies with `"seq"` (the baseline, or `0` when nothing is stored: resuming from `0` fails once something has been published, because the server can't tell whether earlier messages expired); a reconnecting client sends `since_seq` (the last `seq` it processed) and receives `subscription_succeeded`, the missed frames in order, then live frames — no gaps or duplicates (live frames are held while history is read, and a long replay waits for the socket instead of overflowing its outbox). If history no longer covers `since_seq` (trimmed, expired, restarted, or history disabled) the client gets `{"event": "karu_internal:resume_failed", "channel", "data": {"since_seq", "seq", "reason": "history_gap" | "history_disabled"}}` and should re-fetch its state over HTTP. Replays ignore `to_others` exclusions (socket ids change on reconnect). `karu.reverb.subscribe_and_reply(hub, conn, channel, member=None, since_seq=None)` is the same flow for custom protocols.

## URL Generation and Signed URLs (`karu.urls`)

Access the per-app `Generator` via `app.urls` (or `request.app.url_for(...)` / `app.url_for(...)`):

- `urls.has(name) -> bool`
- `urls.to(path, query=None) -> str` (already-absolute URLs such as `https://...` or `//cdn...` pass through unchanged, plus `query`). `path` may have its own query and fragment: `urls.to("/posts?page=2#comments")`
- `urls.route(name, *params, **named_params) -> str`
- `urls.route_path(name, *params, **named_params) -> str`: the same address without scheme and host, such as `/posts/5`
- `urls.signed_route(name, *params, **named_params) -> str`
- `urls.temporary_signed_route(name, lifetime, *params, **named_params) -> str`
- `urls.temporary_signed_route_until(name, expires, *params, **named_params) -> str`
- `urls.temporary_signed_url(path, lifetime, query=None) -> str`
- `urls.temporary_signed_url_until(path, expires, query=None) -> str`
- `urls.verify(raw_path, raw_query, *, ignore=())` / `urls.verify_request(request, *, ignore=())`

`route()`, `signed_route()`, `temporary_signed_*()` and `app.url_for()` already return absolute `APP_URL`-based URLs; use them directly in emails. Use `route_path()` for links and forms within the app: they work on any host the app is reached at, such as `127.0.0.1` while `APP_URL` says `localhost`.

Low-level helpers exported by `karu.urls`: `EXPIRES_PARAM`, `SIGNATURE_PARAM`, `SIGNED_URL_DOMAIN`, `RouteResolver`, `canonical_message`, `sign_bytes`, `verify`.

Protect signed routes with `ValidateSignature` (imported from `karu.middleware`, not `karu.urls`):

```python
from datetime import timedelta

from karu.middleware import ValidateSignature
from karu.routing import Router
from karu.web import Request, Response, json_response


def web_routes(r: Router) -> None:
    r.get("/invites/{invite}", accept_invite).name("invites.accept").middleware(ValidateSignature())


async def create_invite_link(request: Request, invite_id: int) -> Response:
    url = request.app.urls.temporary_signed_route(
        "invites.accept", timedelta(hours=24), invite=invite_id
    )
    return json_response({"url": url})
```

A signed link covers:

- the path and the query. Parameters named in `ignore=` can be added or changed later, such as tracking parameters. `expires` always counts.
- the domain, when the route has a fixed one of its own (`router.domain("admin.example.com")`), so the link doesn't work on another domain. Links to routes without a domain, with a wildcard one, or with the domain of `APP_URL` itself are not tied to a domain.

## Cookies (`karu.cookie`)

`karu.cookie` provides immutable cookie builders and encryption helpers:

- Builders: `new(...)`, `session(...)`, `forever(...)` (`FOREVER_MAX_AGE`), `forget(...)`, `Cookie`, `SameSite`.
- Crypto: `encrypt(...)`, `decrypt(...)`.

## Diagnosing guard responses: `X-Karu-Reason`

When the app runs with `APP_DEBUG=true` or `APP_ENV=testing`, responses produced by framework guards carry a machine-readable `X-Karu-Reason` header so a 403/409/302/422 can be attributed without guessing (it is **never** emitted in production; `X-CSRF-Error` is kept as before). `TestClient` defaults to `APP_DEBUG=true`; an explicit `APP_ENV=production` switches that default off. `abort()` responses carry a reason too: derived from the status (`400 bad-request`, `401 unauthenticated`, `403 forbidden`, `404 not-found`, `405 method-not-allowed`, `408 request-timeout`, `413 payload-too-large`, `422 validation-failed`, `429 throttled`) or explicit via `abort(410, "gone", reason="book-retired")`; other statuses (e.g. 410) have no reason unless you pass one. Application code can record its own cause with `request.set_reason("my-code")` (first reason wins; `request.reason` reads it), e.g. `request.set_reason("quota-exceeded"); return abort(429, "Quota used up")` or in middleware before returning a custom `Response`.

| Code | Produced by |
| --- | --- |
| `csrf-token-mismatch` | `ValidateCSRFToken` (419) |
| `csrf-session-missing` | `ValidateCSRFToken` (419) when the request carried no session cookie (often `SESSION_SECURE_COOKIE=true` over plain http) |
| `authorization-not-awaited` | an `authorize(...)` that was never awaited (500, every environment) |
| `asset-prefix-not-allowed`, `asset-not-found` | `public_asset_handler()` 404s |
| `websocket-origin-not-allowed` | WebSocket handshake from a disallowed `Origin` (close reason, code `1008`) |
| `inertia-version-mismatch` | `InertiaMiddleware` stale `X-Inertia-Version` (409 + `X-Inertia-Location`) |
| `inertia-location` | `inertia.location()` for Inertia visits (409) |
| `unauthenticated` | `Authenticate` — 401 for JSON/`Accept` clients, redirect to login otherwise |
| `email-unverified` | `RequireVerifiedEmail` redirect (JSON clients get `forbidden`) |
| `insufficient-scope` | `RequireTokenScopes`, for an API token without the scope (403) |
| `forbidden` | `ForbiddenError`, policy denials (403) |
| `throttled` | `Throttle` / login throttling (429) |
| `conflict` | a duplicate value for a unique column (`UniqueViolationError`) or a broken foreign key (`ForeignKeyViolationError`), both 409 |
| `untrusted-host` | `TrustHosts` (400) |
| `validation-failed` | `ValidationError` (422, or 303 back for browser/Inertia requests) |
| `precognition-success` / `precognition-validation-failed` | Precognition 204 / 422 |
| `bad-request`, `not-found`, `method-not-allowed`, `request-timeout`, `payload-too-large` | the matching `HttpError` subclasses |
| `invalid-signature`, `expired-signature` | signed-URL checks (403) |
| `feature-inactive` | `RequireFeature` when a required feature flag is inactive (default 404) |

JSON vs redirect is decided by `request.expects_json()` (`Accept: application/json`, `X-Requested-With`, API prefix/`json_only` routes, Inertia XHR); send `Accept: application/json` from scripts and agents to get status codes instead of redirects.

## Middleware (`karu.middleware`)

Middleware follows `async def handle(request: Request, next: Next) -> Response` (classes with `handle` or callables wrapped with `middleware_func`).

For standard pure-ASGI middleware from Starlette or third-party packages (such as `starlette.middleware.gzip.GZipMiddleware` or `HTTPSRedirectMiddleware`), pass `Options(asgi_middleware=(starlette.middleware.Middleware(GZipMiddleware, minimum_size=500),))` or call `registrar.asgi_middleware(GZipMiddleware, minimum_size=500)`. `BaseHTTPMiddleware` subclasses are rejected at boot because they break streaming and `ContextVar` isolation.

Default global stack configured during `App` boot:

1. `TrustHosts(app_url=cfg.app.url, env=cfg.app.env)`
2. `HandleCORS` (from `options.cors` or `cfg.cors`)
3. `SecurityHeaders()`
4. `SpoofMethods()` (`ALLOWED_SPOOF_METHODS`)
5. `TrimStrings()` (`DEFAULT_TRIM_EXCEPT`)
6. `ConvertEmptyStrings()` (validation gives a [blank field its default](validation-and-security.md))

Other exports in `karu.middleware`:

- `CacheHeaders(*, cache_control="", etag=False)`, with keyword arguments only, as in `CacheHeaders(cache_control="public, max-age=60")` (a value that allows reuse is only added to successful `GET` and `HEAD` responses; a restrictive one such as `no-store`, `private` or `max-age=0` goes on every response the handler returns, but not on errors it raises). A response that sets a cookie, such as the session cookie, is never shared: Karu adds `private` to its `Cache-Control` and removes `public`. See [Pages that caches can share](#pages-that-caches-can-share).
- `PreventStaleDatabaseReads` (pins subsequent client reads to the primary DB for a short cookie-tracked window after a write)
- `ValidateSignature`
- `Middleware`, `MiddlewareFn`, `MiddlewareStack`, `MiddlewareStacks`, `Next`, `compose`, `middleware_func`, `PEEK_LIMIT`

> **Headless JSON API note:** The default `global_` stack applies `TrimStrings()`, `ConvertEmptyStrings()`, `SpoofMethods()`, and `SecurityHeaders()` (including `X-Frame-Options: SAMEORIGIN`) to all routes. If a headless JSON API must preserve raw whitespace or empty strings instead of converting `""` to `None`, remove `TrimStrings` / `ConvertEmptyStrings` inside your `Options(middleware=...)` hook.
>
> **`SecurityHeaders` defaults:** the responses of your routes, error pages included, get `X-Frame-Options: SAMEORIGIN`, `X-Content-Type-Options: nosniff` and `Referrer-Policy: strict-origin-when-cross-origin`. HTML pages also get `Content-Security-Policy: base-uri 'self'; object-src 'none'` and `Permissions-Policy: camera=(), geolocation=(), microphone=()`, so allow what your pages use, such as the camera or a PDF in an `<object>`. A header that a response already has is kept. `Strict-Transport-Security`, which makes browsers refuse plain `http`, is off until you pass `hsts=`: turn it on once the whole site runs on `https`, unless your proxy already sends it. Browsers remember it for `max-age` seconds, so start with a short time. Karu's own error pages have an inline `<style>`; a policy that restricts styles keeps their look with `f"style-src 'self' {BUILT_IN_STYLE_SOURCE}"`, imported from `karu.web`. To change the defaults, replace the middleware in your `Options(middleware=...)` hook, where `None` leaves a header out:
>
> ```python
> stacks.global_.replace(
>     SecurityHeaders,
>     SecurityHeaders(
>         content_security_policy="base-uri 'self'; object-src 'none'; frame-ancestors 'self'",
>         permissions_policy="camera=(self), geolocation=(), microphone=()",
>         hsts="max-age=31536000; includeSubDomains",
>     ),
> )
> ```
>
> The default policy doesn't restrict scripts, because a stricter one depends on what your pages load. Add `script-src` yourself, and test it with the Vite dev server too.
>
> **`TrustHosts` environment behavior:** `TrustHosts` skips `Host` header checks when `APP_ENV` is `local` or `testing`. To verify `400 Bad Request` enforcement for untrusted hosts locally or in tests, test with `APP_ENV=production` or register `TrustHosts(hosts=..., env="production")` explicitly.
>
> A refused request logs `http.untrusted_host` with the host it asked for, at most once a minute. The health and readiness probes don't check the host, so they stay `200` when `APP_URL` is wrong.
>
> **`TRUSTED_PROXIES` default:** `ServerConfig.trusted_proxies` defaults to `()` (fail-closed), so untrusted `X-Forwarded-For` / `X-Forwarded-Proto` / `X-Forwarded-Host` headers are stripped by default. Behind a reverse proxy, set `TRUSTED_PROXIES` explicitly to your proxy IPs/CIDRs (e.g. `127.0.0.1,::1`). Wildcard `*` logs a `security.trusted_proxies_wildcard` warning to the app logger in `production`. The standard `Forwarded` header is read only when the proxy sends no `X-Forwarded-For`, `-Proto` or `-Host` header. In both families only the values that your outermost trusted proxy added are believed. With `*`, only the nearest proxy counts, so behind several proxies list the addresses of all of them. Let your proxies overwrite or remove the forwarded headers that they don't all append to, because a client could send those.
>
> **Multipart method spoofing limit (`SpoofMethods`):** `SpoofMethods` only peeks the first `PEEK_LIMIT` (`65536` bytes / 64 KB) of `multipart/form-data` bodies to stay lossless and bounded. Always place `<input type="hidden" name="_method" ...>` (or `{{ method_field('PUT') }}`) **before** file inputs in multipart HTML forms; otherwise large uploads pushed past 64 KB will cause method spoofing to be missed and return `405 Method Not Allowed`.

### Site-wide password gate (`SiteLock`)

For staging, preview, or pre-launch deployments, prepend `SiteLock` to `stacks.global_` so visitors must enter a shared password before any route, login redirect, or API endpoint is reachable:

```python
# app/services.py
from dataclasses import dataclass
from typing import Self

from karu import services_of
from karu.config import Env, SecretStr


@dataclass(slots=True)
class Services:
    site_lock_password: SecretStr

    @classmethod
    def build(cls, env: Env) -> Self:
        return cls(site_lock_password=env.secret("SITE_LOCK_PASSWORD"))


def services() -> Services:
    return services_of(Services)


# app/bootstrap.py
from app.services import services
from karu.config import Config
from karu.middleware import MiddlewareStacks, SiteLock


def _configure_middleware(stacks: MiddlewareStacks, cfg: Config) -> None:
    del cfg
    stacks.global_.prepend(
        SiteLock(
            password=lambda _r: services().site_lock_password,  # off when empty
            message="Private staging preview.",
        )
    )
```

`SiteLock` is off by default when `password`, `password_hash`, or `setting_key` resolves to an empty value (pass `enabled=True` to fail closed if the secret is missing). It supports Argon2id/bcrypt hashes via `app.hasher`, constant-time plaintext secrets, and live runtime `karu.settings` via `setting_key=`. Unlocked visitors receive an AES-256-GCM encrypted `HttpOnly` + `SameSite=Lax` cookie bound to the active credential fingerprint (so rotating the password immediately invalidates existing cookies) and server-side expiry via `karu.dates.now()`. Locked browser requests return HTTP `403` with a self-contained mobile-first unlock page themed with `/_karu/theme.css` (`Cache-Control: no-store`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `noindex`), wrong passwords return `422`, JSON/API requests receive `403 {"error": "Site is locked."}`, and Inertia requests receive `409` with `X-Inertia-Location`. Unlock `POST` requests enforce same-origin checks (`Sec-Fetch-Site` / `Origin` / `Referer`), per-IP rate limiting via `app.rate_limiter`, and `is_safe_redirect()` on the `next` target. Default exempt paths are `DEFAULT_SITE_LOCK_EXEMPT` (`("/up", "/ready", "/_karu/")`). In tests, call `await client.unlock_site("...")` on `TestClient`.

### Pages that caches can share

Every response of a stack with `StartSession()` sets the session and `XSRF-TOKEN` cookies, so Karu marks it `private`. Mark a page that is the same for every visitor `shareable()`, and a CDN or proxy can keep it:

```python
from karu.middleware import CacheHeaders
from karu.routing import Router


def web(r: Router) -> None:
    pages = r.shareable().middleware(CacheHeaders(cache_control="public, max-age=60"))
    pages.get("/", home)
    pages.get("/articles/{slug}", show_article)
    r.get("/contact", contact_form)  # has a form, so it keeps its session
```

A `shareable()` route is answered as if nobody was signed in, whoever asks:

- `StartSession` does nothing: `request.session` is `None`, no cookie is set, and the visitor's own session, login and flash messages stay as they are for the next page.
- Cookies, `Referer` and headers that hold credentials (`Authorization`, `X-Api-Key` and other names of tokens and secrets) are taken off the request before the stack's and the route's middleware run. So `request.user()` is `None`, `SetLocale()` goes by `Accept-Language` alone, and `back()` leads to its fallback. `Authenticate()` refuses everyone.
- The response is still `private` if it sets a cookie, if a user was bound to the request, or if a session was started in the global stack.
- Requests with `X-Inertia` or `X-Requested-With` are answered `no-store`, and `X-Inertia-*` and `Precognition` headers without `X-Inertia` are taken off. Responses vary on `Accept`.
- Only `GET` and `HEAD` routes can be shareable, and not `precognitive()` ones. Anything else stops the app at startup.

What to do in your app:

- **Keep forms on pages of their own.** The CSRF token belongs to a session, so `csrf_token()` and `csrf_field()` raise an error on a shareable page. That includes error views and layouts shown there: with a form in them, Karu falls back to its plain error page. An Inertia form can't be detected: its first submit would be a `419`, because no `XSRF-TOKEN` cookie was set. Visiting any other page first, also by an Inertia link, sets it.
- **Don't tell visitors apart in some other way,** such as by `request.ip` or a header of your own, like one that a login proxy adds. Karu doesn't take those off. Global middleware runs before the route is known and still sees everything.
- **Configure the CDN to follow `Vary`.** `SetLocale()` varies pages by `Accept-Language`, and Inertia by `X-Inertia`. Many CDNs ignore `Vary` by default: add both headers to the cache key, or put the language in the URL and don't cache requests with `X-Inertia`. Karu answers those with `no-store`. The same goes for `Accept` if a page answers with JSON or HTML depending on it.

Customize `global_`, `web`, `api`, `bare`, and `reverb` stacks via `Options(middleware=hook)` or `registrar.middleware(hook)`. The hook is `hook(stacks)` or `hook(stacks, cfg)`; the two-argument form receives the loaded `Config`, e.g. `stacks.global_.replace(TrustHosts, TrustHosts(("api.example.com",), app_url=cfg.app.url, env=cfg.app.env))`. Standalone `reverb:start` uses `stacks.reverb` when populated and falls back to `stacks.web` otherwise.

`Throttle` adds `X-RateLimit-Limit` / `X-RateLimit-Remaining` to every response that consumed a hit, including error responses raised downstream (`422`, `403`, ...).

`app.route_entries()` returns `RouteTableEntry` frozen dataclasses (the `route:list` rows): `methods` (tuple), `uri`, `name` (`""` when unnamed), `domain` (`""` when none), `stack` (`"web"`, `"api"`, `"bare"`), `middleware_count` (route middleware), `stack_middleware_count`, `global_middleware_count`. Serialize with `dataclasses.asdict(entry)`. There are no request/response schemas in it. Additional subsystem middleware lives in its own package: `StartSession` / `EncryptCookies` / `ValidateCSRFToken` (`karu.session`), `Authenticate` / `RedirectIfAuthenticated` / `RequireVerifiedEmail` (`karu.auth`), `Throttle` (`karu.rate`), `HandlePrecognition` (`karu.validation`), `InertiaMiddleware` (`karu.inertia`), and `RequireFeature(*features, scope=None, status=404, on_inactive=None)` (`karu.feature` — gates routes on active feature flags using `request.user()` or a custom `scope(request)`).
