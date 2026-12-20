# HTTP and Routing

## Requests and Responses (`karu.web`)

Handlers have the async signature `async def handler(r: Request) -> Response`.

Response builders exported by `karu.web`:

- `text(content, *, status=200, headers=None)`
- `html(content, *, status=200, headers=None)`
- `json(data, *, status=200, headers=None)`
- `created(data=None, *, location=None, headers=None)`
- `no_content(*, headers=None)`
- `file(path, *, media_type=None, headers=None)`
- `download(path, filename=None, *, media_type=None, headers=None)`
- `redirect(url, *, status=302, headers=None)` / `redirect_route(...)` / `back(...)`
- `is_safe_redirect(target, *, allowed_host=None, allowed_scheme=None)`
- `stream(...)` / `json_stream(...)`
- `event_stream(gen, *, status=200, headers=None)` with `SSEEvent(data="", event=None, id=None, retry=None, comment=None)` (sets `Cache-Control: no-cache` and `X-Accel-Buffering: no`)

Error helpers:

- `abort(status, detail=None)` / `abortf(status, fmt, *args)` / `fail(exc)` — **`abort()` returns a `Response` rather than raising**, so always write `return abort(422, "...")` (calling `abort(...)` without `return` silently continues handler execution).
- `Errors` and `render_error` customize error rendering.

Per-route body/upload limits use `Limits`:

```python
from karu.web import Limits

upload_limits = Limits(body=1024 * 1024, uploads=20 * 1024 * 1024, max_files=10, max_fields=100)
```

`karu.web` also exports `ASGIReceive`, `ASGISend`, `BoundedReceive`, `InputTransform`, `Kernel`, `LifecycleHook`, `Proxies`, `Request`, `Response`, `StreamFactory`, `FORWARDED_HEADERS`, `SECRET_HEADERS`, `ip_network`, `parse_proxies`, `public_asset_handler`, and `scrub_headers`.

> **Note:** HTTP errors (`HttpError`, `NotFoundError`, etc.) live in `karu._internal.errors`; prefer `abort()` / `abortf()` in handlers. `r.path_int(name)` raises `NotFoundError` (HTTP `404`) when a path segment is not a valid integer. Unmatched `404` responses and errors raised in global middleware (such as `400` from `TrustHosts`) invoke `Errors.render` outside `stacks.web`, so `auth_user()` is `None` and CSRF/session template helpers return empty strings on those responses. `HandleCORS` returns preflight and rejected CORS responses directly without calling `Errors.render`.

## Routing (`karu.routing`)

Register routes on `Router` inside your `web`, `api`, or `bare` route hooks:

```python
from karu.routing import Router
from karu.web import Limits, Request, Response, json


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
- **WebSockets:** `websocket(uri, handler)` registers an ASGI WebSocket route matched under the synthetic `"WEBSOCKET"` method (`WEBSOCKET_METHOD`, kept separate from `_ALL_METHODS`, so `any()` never matches WebSockets). Handlers receive a `KaruWebSocket` (`WebSocket`) with `app`, `path_params`, `path_value(name)`, `ip`, `is_secure`, and `host`, running inside a `UnitScope`. HTTP `Response`-returning middleware does not run on WebSocket handshakes; `TrustHosts` host validation (from global, stack, and route middleware, closing with `1008` on untrusted `Host`) and `route.timeout` (closing with `1001` on timeout) are enforced, and untrusted forwarded headers are stripped from `ws.headers`. Authenticate inside the WebSocket handler or via `ChannelHub.authorize()`. `karu.reverb` provides a standalone in-process `ChannelHub` / `Reverb` pub/sub hub (`authorize`, `can_subscribe`, `subscribe`, `unsubscribe`, `disconnect`, `broadcast`, `members`, `channels`, `connection_count`) and `ChannelMember` (bind via app services or `Options` when sharing across handlers). Distributed multi-node Reverb and `inertia.live()` remain deferred to `v0.2.0+`.
- **Shortcuts:** `redirect(uri, target, status=302)`, `permanent_redirect(uri, target)`, `view(uri, template, data=None)`, `inertia(uri, component, props=None)`, `fallback(handler)`.
- **Grouping & metadata:** `prefix(value)`, `name(value)`, `domain(value)`, `stack(value)`, `middleware(*items)`, `without(*items)`, `limits(value)`, `timeout(seconds)`, `where(param, constraint)`, `json_only(flag=True)`, `precognitive(flag=True)` (the returned `RouteGroup` supports both `.group(fn)` for nested blocks and direct verb/shortcut chaining: `.get()`, `.post()`, `.put()`, `.patch()`, `.delete()`, `.options()`, `.any()`, `.match()`, `.websocket()`, `.view()`, `.inertia()`).
- **Resources:** `resource(name, target, *, only=None, except_=None, middleware=None, parameter=None)` and `singleton(...)`.
- **Inspection & validation:** `router.routes` (property returning `tuple[Route, ...]`), `compile(health_path="/up")`, plus helpers `register_resource`, `register_singleton`, `compile_router`, `validate_routes`, `singularize`.

## URL Generation and Signed URLs (`karu.urls`)

Access the per-app `Generator` via `app.urls` (or `r.app.url_for(...)` / `app.url_for(...)`):

- `urls.has(name) -> bool`
- `urls.to(path, query=None) -> str`
- `urls.route(name, *params, **named_params) -> str`
- `urls.signed_route(name, *params, **named_params) -> str`
- `urls.temporary_signed_route(name, lifetime, *params, **named_params) -> str`
- `urls.temporary_signed_route_until(name, expires, *params, **named_params) -> str`
- `urls.temporary_signed_url(path, lifetime, query=None) -> str`
- `urls.temporary_signed_url_until(path, expires, query=None) -> str`
- `urls.verify(raw_path, raw_query, *, ignore=())` / `urls.verify_request(request, *, ignore=())`

Low-level helpers exported by `karu.urls`: `EXPIRES_PARAM`, `SIGNATURE_PARAM`, `SIGNED_URL_DOMAIN`, `RouteResolver`, `canonical_message`, `sign_bytes`, `verify`.

Protect signed routes with `karu.middleware.ValidateSignature`.

## Cookies (`karu.cookie`)

`karu.cookie` provides immutable cookie builders and encryption helpers:

- Builders: `new(...)`, `session(...)`, `forever(...)` (`FOREVER_MAX_AGE`), `forget(...)`, `Cookie`, `SameSite`.
- Crypto: `encrypt(...)`, `decrypt(...)`.

## Diagnosing guard responses: `X-Karu-Reason`

When the app runs with `APP_DEBUG=true` or `APP_ENV=testing`, responses produced by framework guards carry a machine-readable `X-Karu-Reason` header so a 403/409/302/422 can be attributed without guessing (it is **never** emitted in production; `X-CSRF-Error` is kept as before). Application code can record its own cause with `r.set_reason("my-code")` (first reason wins; `r.reason` reads it).

| Code | Produced by |
| --- | --- |
| `csrf-token-mismatch` | `ValidateCSRFToken` (403) |
| `inertia-version-mismatch` | `InertiaMiddleware` stale `X-Inertia-Version` (409 + `X-Inertia-Location`) |
| `inertia-location` | `inertia.location()` for Inertia visits (409) |
| `unauthenticated` | `Authenticate` — 401 for JSON/`Accept` clients, redirect to login otherwise |
| `email-unverified` | `RequireVerifiedEmail` redirect (JSON clients get `forbidden`) |
| `forbidden` | `ForbiddenError`, policy denials (403) |
| `throttled` | `Throttle` / login throttling (429) |
| `untrusted-host` | `TrustHosts` (400) |
| `validation-failed` | `ValidationError` (422, or 303 back for browser/Inertia requests) |
| `precognition-success` / `precognition-validation-failed` | Precognition 204 / 422 |
| `bad-request`, `not-found`, `method-not-allowed`, `request-timeout`, `payload-too-large` | the matching `HttpError` subclasses |
| `invalid-signature`, `expired-signature` | signed-URL checks (403) |

JSON vs redirect is decided by `r.expects_json()` (`Accept: application/json`, `X-Requested-With`, API prefix/`json_only` routes, Inertia XHR); send `Accept: application/json` from scripts and agents to get status codes instead of redirects.

## Middleware (`karu.middleware`)

Middleware follows `async def handle(r: Request, next: Next) -> Response` (classes with `handle` or callables wrapped with `middleware_func`).

Default global stack configured during `App` boot:

1. `TrustHosts(app_url=cfg.app.url, env=cfg.app.env)`
2. `HandleCORS` (from `options.cors` or `cfg.cors`)
3. `SecurityHeaders()`
4. `SpoofMethods()` (`ALLOWED_SPOOF_METHODS`)
5. `TrimStrings()` (`DEFAULT_TRIM_EXCEPT`)
6. `ConvertEmptyStrings()`

Other exports in `karu.middleware`:

- `CacheHeaders`
- `ValidateSignature`
- `Middleware`, `MiddlewareFn`, `MiddlewareStack`, `MiddlewareStacks`, `Next`, `compose`, `middleware_func`, `PEEK_LIMIT`

> **Headless JSON API note:** The default `global_` stack applies `TrimStrings()`, `ConvertEmptyStrings()`, `SpoofMethods()`, and `SecurityHeaders()` (including `X-Frame-Options: SAMEORIGIN`) to all routes. If a headless JSON API must preserve raw whitespace or empty strings instead of converting `""` to `None`, remove `TrimStrings` / `ConvertEmptyStrings` inside your `Options(middleware=...)` hook.
>
> **`TrustHosts` environment behavior:** `TrustHosts` skips `Host` header checks when `APP_ENV` is `local` or `testing`. To verify `400 Bad Request` enforcement for untrusted hosts locally or in tests, test with `APP_ENV=production` or register `TrustHosts(hosts=..., env="production")` explicitly.
>
> **`TRUSTED_PROXIES` default:** `ServerConfig.trusted_proxies` defaults to `("*",)` for v0.1.0 compatibility, which lets any direct TCP peer supply `X-Forwarded-For` / `X-Forwarded-Proto` / `X-Forwarded-Host` headers (and emits a `karu.runtime` `security.trusted_proxies_wildcard` warning when `APP_ENV=production`). In production, always set `TRUSTED_PROXIES` explicitly to your reverse proxy IPs/CIDRs (e.g. `127.0.0.1,::1`) or `""` when serving clients directly.
>
> **Multipart method spoofing limit (`SpoofMethods`):** `SpoofMethods` only peeks the first `PEEK_LIMIT` (`65536` bytes / 64 KB) of `multipart/form-data` bodies to stay lossless and bounded. Always place `<input type="hidden" name="_method" ...>` (or `{{ method_field('PUT') }}`) **before** file inputs in multipart HTML forms; otherwise large uploads pushed past 64 KB will cause method spoofing to be missed and return `405 Method Not Allowed`.

Customize `global_`, `web`, `api`, and `bare` stacks via `Options(middleware=hook)` or `registrar.middleware(hook)`. Additional subsystem middleware lives in its own package: `StartSession` / `EncryptCookies` / `ValidateCSRFToken` (`karu.session`), `Authenticate` / `RedirectIfAuthenticated` / `RequireVerifiedEmail` (`karu.auth`), `Throttle` (`karu.rate`), `HandlePrecognition` (`karu.validation`), and `InertiaMiddleware` (`karu.inertia`).
