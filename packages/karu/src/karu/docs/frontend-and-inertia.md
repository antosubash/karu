# Frontend and Inertia

## Sync Jinja2 Views (`karu.view`)

Karu renders templates synchronously with Jinja2 (`enable_async=False`) via `ViewEngine` (accessible on `app.views`):

- Methods: `register_namespace(ns, path)`, `register_function(name, fn)`, `share(key, value)`, `share_request(fn)`, `exists(name)`, `render(name, context)`, `view(name, context)`.
- Top-level helpers: `view`, `share`, `vendor_asset`, `VendorAssets`, `ViewNotFoundError`.
- Package publishing: `vendor:publish [--namespace=<ns>] [--force]` (`VendorPublishCommand`).

Configure directories with `VIEWS_PATH` (default `"resources/views"`) and `PUBLIC_PATH` (default `"public"`).

### Classic Jinja2 SSR (No Node / Vite)

Every `ViewEngine` registers request-scoped SSR globals backed by active `UnitScope` ContextVars (zero global mutable state):

- CSRF & method spoofing: `csrf_token()`, `csrf_field()` (hidden `_token` input), `method_field(verb)` (hidden `_method` input for `PUT`/`PATCH`/`DELETE`).
- Flash & validation round-trips: `old(key, default="")`, `flash(key, default=None)`, `errors(bag="default")`, `error(key, bag="default")`.
- Routing & auth: `route(name, *params, **named)` and `auth_user(cls=None)`.
- Embedding data: the `|json` filter, `<script>window.STATE = {{ state|json }};</script>`, serializes with Karu's JSON encoder (datetimes, `Decimal`, models; `SecretStr` raises) and escapes `<`, `>`, `&`, `'`, U+2028/9 as `\u` sequences, returning `Markup` so autoescape leaves the quotes alone (do not add `|safe`). It is safe inside `<script>` and single-quoted attributes (`data-state='{{ state|json }}'`). Jinja's built-in `|tojson` uses stdlib `json` and rejects datetimes/`Decimal`.
- Error pages: for HTML requests an error renders `errors/<status>.html` (then `errors/<N>xx.html`) from your views when it exists; see *Error rendering* in [HTTP and Routing](http-and-routing.md).

Configure custom Jinja2 filters or globals once at boot with `Options(configure_views=...)`, and serve plain static files from `public/` using `public_asset_handler()` from `karu.web`:

```python
from karu import Options, Routes
from karu.routing import Router
from karu.view import ViewEngine
from karu.web import public_asset_handler


def configure_views(engine: ViewEngine) -> None:
    engine.env.filters["upper_trim"] = lambda s: str(s).strip().upper()


def web_routes(r: Router) -> None:
    r.get("/static/{path:path}", public_asset_handler("public"))


options = Options(routes=Routes(web=web_routes), configure_views=configure_views)
```

`public_asset_handler()` enforces realpath containment, `X-Content-Type-Options: nosniff`, configurable `Cache-Control`, blocked dotfiles (including symlink targets resolving to dotfiles), sandbox CSP for active types (e.g. SVG/HTML/JSON), and `allow_prefixes=("css/", "js/", "images/", "fonts/")` by default. The captured `{path:path}` is resolved from the public root, so on `"/static/{path:path}"` the URL is `/static/js/app.js`; when the route is mounted at an allowed directory itself (`"/js/{path:path}"`), the captured path is relative to it and `/js/app.js` serves `public/js/app.js`. Its `404`s carry `X-Karu-Reason: asset-prefix-not-allowed` (path outside `allow_prefixes`) or `asset-not-found` in debug/testing.

> **`stacks.web` starts empty:** `App` populates only `stacks.global_` by default. For classic Jinja2 SSR forms, flash messages, and session auth, explicitly register `EncryptCookies()`, `StartSession()`, and `ValidateCSRFToken()` (plus optional `ViaGuard(..., is_optional=True)`) on `stacks.web` in `Options(middleware=...)`. Otherwise `csrf_token()`, `csrf_field()`, `old()`, `flash()`, and `error()` silently return empty values / `None`.
>
> **Error responses bypass `stacks.web`:** Unmatched `404` responses and global-middleware errors (`400`/`403`) run outside `stacks.web` so invalid hosts or 404 scans never create sessions or run auth lookups. On shared error layouts, expect `auth_user()` to be `None` and `csrf_field()` to emit `value=""` (omit CSRF forms inside error views).
>
> **SSR tests with `TestClient` / `httpx2`:** Wildcard `Accept: */*` (the `httpx2` default) resolves to JSON in `wants_json_accept()`. Pass `headers={"Accept": "text/html"}` when testing classic HTML redirects, flash+`303` validation responses, and HTML error pages.

```python
from karu import Options
from karu.middleware import MiddlewareStacks
from karu.session import EncryptCookies, StartSession, ValidateCSRFToken


def configure_middleware(stacks: MiddlewareStacks) -> None:
    stacks.web.append(EncryptCookies(), StartSession(), ValidateCSRFToken())


options = Options(middleware=configure_middleware)
```

## Vite Integration (`karu.vite`)

`Vite` (`app.vite`) resolves assets from `public/build/manifest.json` in production and switches to HMR when `public/hot` exists locally:

- Properties / methods: `is_hmr`, `manifest()`, `clear_cache()`, `version()`, `react_refresh()`, `tags(*entrypoints)`.
- Static build serving: `build_asset_handler(public_path="public")` (exported from `karu.vite`) serves `public/build/{path:path}` with realpath containment, `Cache-Control: public, max-age=31536000, immutable`, `X-Content-Type-Options: nosniff`, and sandbox CSP for active types such as SVG/HTML/JSON.
- In `local` and `testing` environments, `vite()` returns empty markup (`""`) when neither `public/hot` nor `public/build/manifest.json` exists so templates do not need conditional `has_assets` flags. In `production`/`staging`, a missing manifest raises `FileNotFoundError`.
- **Manifest caching:** outside `local`, the parsed manifest and the asset `version()` (also the Inertia version) are cached per `Vite` instance and revalidated with one `stat()` of `manifest.json` per call, so running `pnpm build` on a live server is picked up without a restart (open Inertia pages get a `409` and reload). With several servers, deploy the same build everywhere before switching traffic; `clear_cache()` forces a re-read.
- **HMR (`public/hot`):** the hot file holds the dev server URL **including its base**, e.g. `http://127.0.0.1:5173/build/`; `tags()` and `react_refresh()` join `@vite/client`, entrypoints and `@react-refresh` onto it. A bare origin (`http://127.0.0.1:5173`, written by older scaffolds) is read as `<origin>/<build_dir>` because Karu's scaffold serves the dev server under the same `/build/` base it builds with; to serve from `/`, write `http://127.0.0.1:5173/`.

In the scaffolded starter template (`vite.config.ts`), `publicDir: false` prevents Vite's `outDir inside publicDir` warning, and `karuHotFilePlugin()` writes `public/hot` (the dev server's actual listening origin + `base`, so `pnpm dev --port 8123` needs no other edit; an explicit `server.origin` wins) when the Vite dev server starts and removes it cleanly on close/`SIGHUP`/`SIGINT`/`SIGTERM`/`SIGQUIT`/`exit`. Run it with `APP_ENV=local` (HMR is never used in other environments):

```ts
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { defineConfig } from "vite";

export default defineConfig({
  base: "/build/",
  publicDir: false,
  plugins: [react(), tailwindcss(), karuHotFilePlugin()],
  build: {
    outDir: "public/build",
    manifest: "manifest.json",
    emptyOutDir: true,
    rollupOptions: { input: "resources/js/app.tsx" },
  },
});
```

## Head Tags and JSON-LD (`karu.head`)

`Head` builds escaped `<head>` metadata (`title`, `description`, `canonical`, `robots`, `og`, `twitter`, `theme_color`, `icon`, `preload`, `feed`, `image`, `link`, `paginated`, `json_ld`, `error`, `render`).

`karu.head` also exports:

- Models & helpers: `HeadConfig`, `Feed`, `Icon`, `Image`, `Link`, `Preload`, `ThemeColor`, `apple_touch_icon`, `atom`, `rss`, `canonical_url`, `error_page`.
- Security guards: `guard_head`, `guard_text`, `guard_url`.
- `jsonld` module with Schema.org builders: `organization`, `website`, `article`, `breadcrumb_list`, `event`, `faq_page`, `product`.

In templates the `head` global is both callable (`head()` returns a fresh `Head`) and usable directly as a default `Head`, so `{% if head %}{{ head.render() }}{% endif %}` is safe on pages that did not pass `head`; a context variable named `head` always takes precedence over the global.

Configure defaults via `Options(head=HeadConfig(...))` or a lazy factory `Options(head=lambda cfg: HeadConfig(site_name=cfg.app.name, ...))`.

> **Feeds are discovery tags only:** `karu.head.rss()` and `karu.head.atom()` return `Feed` descriptors that emit HTML `<link rel="alternate">` tags — they are **not** RSS/Atom XML serializers. Because `ViewEngine` loads `.html`, `.jinja`, `.jinja2`, `.txt`, and compound `.html.jinja`/`.html.jinja2`/`.txt.jinja`/`.txt.jinja2` templates (HTML-first lookup, with HTML autoescaping disabled for `.txt*`, and `views.view()` rejecting plain-text templates for HTML responses), build XML feed bodies with stdlib `xml.etree.ElementTree` (or string assembly) and return them with `application/rss+xml` / `application/atom+xml` content types.

## Inertia v3 (`karu.inertia`)

Register `InertiaMiddleware` on your `web` stack and return pages with `render()`:

```python
from karu.inertia import InertiaMiddleware, defer, render
from karu.web import Request, Response


async def dashboard(request: Request) -> Response:
    return await render("Dashboard", {"stats": defer(lambda: load_stats())}, request=request)
```

`render(component, props, *, request=None)` takes `request` as a keyword argument (not the first positional argument).

Key exports in `karu.inertia`:

- Core: `InertiaManager`, `InertiaMiddleware`, `Page`, `render`, `render_page`, `resolve_page_dict`, `location`, `validate_inertia_location`.
- Shared data & flash: `share`, `share_request`, `flash`, `INERTIA_FLASH_KEY`, `INERTIA_SHARED_EXTRA_KEY`.
- Prop helpers: `lazy` (`LazyProp`), `optional` (`OptionalProp`), `always` (`AlwaysProp`), `defer` (`DeferProp`), `merge` (`MergeProp`), `deep_merge`, `once` (`OnceProp`), `scroll` (`ScrollProp`), `live` (`LiveProp`, `LIVE_EVENT_NAME`, `broadcast_live`).
- Big integers: `preserve_big_integers` (`JS_MAX_SAFE_INT`).
- SSR & DevTools: `SSRClient`, `SSRResponse`, `DevToolsEntry`, `DevToolsRecorder`.

Configure via `INERTIA_ROOT_VIEW` (`"app"`), `INERTIA_SSR_ENABLED` (`False`), `INERTIA_SSR_URL` (`"http://127.0.0.1:13714/render"`), `INERTIA_SSR_TIMEOUT` (`2s`), `INERTIA_DEVTOOLS_HOSTS`, and `INERTIA_ENCRYPT_HISTORY` (`False`).

- **CSRF (`XSRF-TOKEN` cookie):** `StartSession` issues a readable `XSRF-TOKEN` cookie (matching the session CSRF token) on responses alongside `ValidateCSRFToken`, which verifies `X-CSRF-TOKEN`, `X-XSRF-TOKEN`, or `_token` form/JSON fields. On failure, `CSRFTokenMismatchError` returns HTTP `419` ("Page Expired"; rendered as the Inertia error page with `InertiaMiddleware(render_errors=True)`) with header `X-CSRF-Error: token-mismatch`.
- **Validation error bag shape:** Failed web validations flash errors into the shared `errors` prop shaped as `Record<string, string[]>` (each field maps to a list of error message strings). The scaffold's `resources/js/global.d.ts` tells `@inertiajs/core` so (`declare module "@inertiajs/core" { interface InertiaConfig { errorValueType: string[] } }`), making `form.errors.email` a `string[]` (render `form.errors.email?.[0]`); `@inertiajs/core` is a direct dependency because pnpm only applies the augmentation then. Add your shared props (`sharedPageProps`) and flash type (`flashDataType`) to the same interface.
- **`InertiaMiddleware(render_errors=True)`** renders `403`/`404`/`419`/`500`/`503` `HttpError`s as the `Error` page for Inertia visits and HTML requests, keeping the error's headers (`X-CSRF-Error`, …) and `X-Karu-Reason`. Clients that expect JSON (`Accept: application/json`, non-Inertia XHR) still get the regular JSON error.
- **Testing:** use `client.inertia().get(url)` (sends `X-Inertia` and the current `X-Inertia-Version`) or `client.inertia_headers()`; see `testing.md`.

### Realtime Live Props (`karu.inertia.live`)

Subscribe individual Inertia props to Karu Reverb channels so changes broadcast from handlers or background jobs trigger targeted Inertia partial reloads (`router.reload({ only: [...] })`):

```python
from karu.inertia import broadcast_live, live, render
from karu.web import Request, Response


async def orders_page(request: Request) -> Response:
    return await render(
        "Orders",
        {
            "orders": live("private-orders", lambda: load_orders(), throttle_ms=250),
        },
        request=request,
    )


async def notify_orders_updated() -> None:
    await broadcast_live("private-orders", props=["orders"])
```

- `live(channel, value, *, event=LIVE_EVENT_NAME, throttle_ms=0)` validates channel names using Reverb's rules (1–200 ASCII chars, rejecting `:`, whitespace, and control characters), evaluates `value` on initial render and on partial reloads requesting that prop, and emits a `liveProps` metadata map on the Inertia page payload (`{propKey: {"channels": [...], "event": ..., "throttleMs": ...}}`).
- `broadcast_live(channel, *, event=LIVE_EVENT_NAME, props=None, except_socket_id=None)` publishes `{"props": list(props) | None}` through `karu.broadcast.broadcast()`, integrating automatically with `BroadcastFake`, `LocalDriver` (`ChannelHub`), `RedisDriver`, `to_others()`, and database `after_commit`.
- On the client, call `useLiveProps()` from `resources/js/hooks/useLiveProps.ts` (included in the starter template) inside your React page component. It subscribes to the Reverb WebSocket endpoint (`/ws` by default), authorizes `private-`/`presence-` channels against `/broadcasting/auth`, coalesces bursts with `throttleMs`, and calls `router.reload({ only: [...] })`.

## Scaffolding New Apps (`karu new`)

Generate a full-stack Karu + Inertia + React + Vite + Tailwind project, a headless JSON API (`--api`), or a pure-Python Jinja2 SSR app (`--ssr`):

```bash
karu new my-app
karu new my-app --ssr
karu new my-app --api
karu new my-app --dir=/path/to/parent --force
karu new my-api --api --db=postgres --redis
karu new my-app --karu-source=git+https://github.com/<owner>/karu.git@main
```

**Installing karu.** When `karu new` runs from a source checkout (`--karu-source=auto`, the default), it writes `[tool.uv.sources] karu = { path = "<karu checkout>/packages/karu", editable = true }` (relative when the app lives inside the checkout); when run from an installed package, it installs `karu` from PyPI. `--karu-source` also accepts a path to a karu checkout, `git+<url>[@<rev>]` (with `subdirectory = "packages/karu"`) or `pypi` (no source override). The printed next steps (`uv sync`, `migrate`, `serve`, `pytest`) then work as-is.

**Generated `pyproject.toml`.** Dependencies are `karu[<db>[,redis]]` from `--db=sqlite|postgres` (default `sqlite`) and `--redis` (which also seed `DB_URL` / `REDIS_URL` in `.env`); the dev group adds `karu[testing]` (Faker for factories), pytest, ruff and ty. It carries pytest, ruff lint rules and `[tool.ty.environment] root = ["."]`, so `ruff check`, `ty check` and `pytest` work standalone *and* inside another workspace (the app's `app` package never resolves to someone else's).

Every scaffold uses the same folders (see [Application layout](structure-and-config.md#application-layout)), with registry tuples such as `MIGRATIONS`, `COMMANDS` and `JOBS` that the `make:*` commands extend, and `create_options(env: Env | None = None)` passing `base_path=APP_ROOT` (so `.env` is read from the app even when run from elsewhere).

**Inertia scaffold wiring.** The default web stack is `EncryptCookies()`, `StartSession()`, `InertiaMiddleware(render_errors=True)` (renders `resources/js/pages/Error.tsx`, also used by the 404 fallback), an app-level `ShareInertiaProps` middleware, `SetLocale()` (see [Localization](localization.md)) and `ValidateCSRFToken()`. `ShareInertiaProps` (`app/middleware.py`) shares `auth.user` lazily via `inertia.share_request("auth", fn)` — callables are evaluated per request when the page renders, after inner middleware such as `Authenticate()` has bound the user. A sample `POST /greetings` (`greetings.store`) shows `inertia.flash()` + 303 redirect, and the app ships a `users` migration, a `User` model and `Options(users=ModelUsers(User, ...))`. Inertia's client echoes the `XSRF-TOKEN` cookie as `X-XSRF-TOKEN`; in tests do the same (`headers={"X-XSRF-TOKEN": client.cookies["XSRF-TOKEN"]}`).

`karu.scaffold` exports `APP_NAME_RE`, `NewCommand`, and `scaffold_app` (accepting `api=True` or `ssr=True`, mutually exclusive). The default template includes `main.py`, `app/bootstrap.py`, `app/routes/`, `app/handlers/`, `app/services.py`, `app/commands/`, `app/events/`, `app/listeners/`, `app/jobs/`, `resources/views/app.html`, `resources/js/app.tsx`, `resources/js/pages/Welcome.tsx`, `resources/js/pages/Error.tsx`, `app/middleware.py`, `app/models/user.py`, `app/database/`, `resources/css/app.css`, `vite.config.ts`, `tsconfig.json`, `package.json`, `pyproject.toml`, `.env.example`, `README.md`, `AGENTS.md`, `CLAUDE.md`, `tests/conftest.py`, and `tests/feature/test_welcome.py`; `--ssr` emits a pure-Python layout with `EncryptCookies`, `StartSession`, `ValidateCSRFToken`, `HeadConfig`, `public_asset_handler()`, and Jinja2 templates in `resources/views/`.
