# Frontend and Inertia

## Sync Jinja2 Views (`karu.view`)

Karu renders templates synchronously with Jinja2 (`enable_async=False`) via `ViewEngine` (accessible on `app.views`):

- Methods: `register_namespace(ns, path)`, `register_function(name, fn)`, `register_filter(name, fn)`, `share(key, value)`, `share_request(key, value)`, `exists(name)`, `render(name, data=None)`, `view(name, data=None, *, status=200)`.
- Missing variables render as nothing. With `APP_ENV=local` or `testing`, or `APP_DEBUG=true`, showing or looping over one also logs a `view.undefined` warning that names it; `{% if x %}`, `is defined` and `|default` stay silent. To raise instead, set `engine.env.undefined = jinja2.StrictUndefined` in `Options(configure_views=...)`.
- Top-level helpers: `view`, `share`, `vendor_asset`, `VendorAssets`, `ViewNotFoundError`.
- Package publishing: `vendor:publish [--namespace=<ns>] [--force]` (`VendorPublishCommand`) copies package views to `<VIEWS_PATH>/vendor/<ns>/` and package assets to `<PUBLIC_PATH>/vendor/<ns>/`. The app uses these copies instead of the package's files.
- Package assets: `vendor_asset(ns, path)` returns a URL with the file's content hash (`?v=...`). Browsers may keep that URL for good; any other URL for the file is revalidated on each use.

Configure directories with `VIEWS_PATH` (default `"resources/views"`) and `PUBLIC_PATH` (default `"public"`).

### Classic Jinja2 SSR (No Node / Vite)

Every `ViewEngine` registers request-scoped SSR globals backed by active `UnitScope` ContextVars (zero global mutable state):

- CSRF & method spoofing: `csrf_token()`, `csrf_field()` (hidden `_token` input), `method_field(verb)` (hidden `_method` input for `PUT`/`PATCH`/`DELETE`).
- Flash & validation round-trips: `old(key, default="")`, `flash(key, default=None)`, `errors(bag="default")`, `error(key, bag="default")`.
- Routing & auth: `route(name, *params, **named)`, `route_path(name, *params, **named)` (without the host, for links within the app) and `auth_user(cls=None)`.
- Embedding data: the `|json` filter, `<script>window.STATE = {{ state|json }};</script>`, serializes with Karu's JSON encoder (datetimes, `Decimal`, models; `SecretStr` raises) and escapes `<`, `>`, `&`, `'`, U+2028/9 as `\u` sequences, returning `Markup` so autoescape leaves the quotes alone (do not add `|safe`). It is safe inside `<script>` and single-quoted attributes (`data-state='{{ state|json }}'`). Jinja's built-in `|tojson` uses stdlib `json` and rejects datetimes/`Decimal`.
- Dates and times: `{{ booking.starts_at|strftime("%d.%m.%Y %H:%M") }}` shows a moment in `APP_TIMEZONE`. `booking.starts_at.strftime(...)` would show the UTC time that Karu stores. For the reader's language, use the [localization filters](localization.md#dates-and-numbers), which need `karu[i18n]`.
- Error pages: for HTML requests an error renders `errors/<status>.html` (then `errors/<N>xx.html`) from your views when it exists; see *Error rendering* in [HTTP and Routing](http-and-routing.md).

Configure custom Jinja2 filters or globals once at boot with `Options(configure_views=...)`, and serve plain static files from `public/` using `public_asset_handler()` from `karu.web`:

```python
from pathlib import Path

from karu import Options, Routes
from karu.routing import Router
from karu.view import ViewEngine
from karu.web import public_asset_handler

PUBLIC_ROOT = Path(__file__).resolve().parent / "public"  # works from any working directory


def configure_views(engine: ViewEngine) -> None:
    engine.env.filters["upper_trim"] = lambda s: str(s).strip().upper()


def web_routes(r: Router) -> None:
    r.get("/static/{path:path}", public_asset_handler(PUBLIC_ROOT))


options = Options(routes=Routes(web=web_routes), configure_views=configure_views)
```

`public_asset_handler()` enforces realpath containment, `X-Content-Type-Options: nosniff`, configurable `Cache-Control`, blocked dotfiles (including symlink targets resolving to dotfiles), sandbox CSP for active types (e.g. SVG/HTML/JSON), and `allow_prefixes=("css/", "js/", "images/", "fonts/")` by default. The captured `{path:path}` is resolved from the public root, so on `"/static/{path:path}"` the URL is `/static/js/app.js`; when the route is mounted at an allowed directory itself (`"/js/{path:path}"`), the captured path is relative to it and `/js/app.js` serves `public/js/app.js`. Its `404`s carry `X-Karu-Reason: asset-prefix-not-allowed` (path outside `allow_prefixes`) or `asset-not-found` in debug/testing.

> **`stacks.web` starts empty:** `App` populates only `stacks.global_` by default. For classic Jinja2 SSR forms, flash messages, and session auth, explicitly register `EncryptCookies()`, `StartSession()`, and `ValidateCSRFToken()` on `stacks.web` in `Options(middleware=...)`. When your app configures `Options(users=ModelUsers(...))`, also add `via(lambda r: r.app.session_guard.authenticate_request(r)).optional()` so public pages populate `auth_user()` for signed-in visitors without blocking guests (`app.session_guard` raises `RuntimeError` if `Options.users` is not set). Otherwise `csrf_token()`, `csrf_field()`, `old()`, `flash()`, and `error()` silently return empty values / `None`.
>
> **Error responses bypass `stacks.web`:** Unmatched `404` responses and global-middleware errors (`400`/`403`) run outside `stacks.web` so invalid hosts or 404 scans never create sessions or run auth lookups. On shared error layouts, expect `auth_user()` to be `None` and `csrf_field()` to emit `value=""` (omit CSRF forms inside error views).
>
> **SSR tests with `TestClient` / `httpx2`:** Wildcard `Accept: */*` (the `httpx2` default) resolves to JSON in `wants_json_accept()`. Use `client.as_browser()` when testing classic HTML redirects, flash+`303` validation responses, and HTML error pages.

```python
from karu import Options
from karu.auth import ModelUsers, via
from karu.middleware import MiddlewareStacks
from karu.session import EncryptCookies, StartSession, ValidateCSRFToken

from app.models import User


def configure_middleware(stacks: MiddlewareStacks) -> None:
    stacks.web.append(
        EncryptCookies(),
        StartSession(),
        # Optional: populates auth_user() on public pages (requires Options(users=...)).
        via(lambda r: r.app.session_guard.authenticate_request(r)).optional(),
        ValidateCSRFToken(),
    )


options = Options(middleware=configure_middleware, users=ModelUsers(User))
```

## Vite Integration (`karu.vite`)

`Vite` (`app.vite`) resolves assets from `public/build/manifest.json` in production and switches to HMR when `public/hot` exists locally:

- Properties / methods: `is_hmr`, `manifest()`, `clear_cache()`, `version()`, `react_refresh()`, `tags(*entrypoints)`.
- Static build serving: `build_asset_handler(public_path="public")` (exported from `karu.vite`) serves `public/build/{path:path}` with realpath containment, `Cache-Control: public, max-age=31536000, immutable`, `X-Content-Type-Options: nosniff`, and sandbox CSP for active types such as SVG/HTML/JSON.
- In `local` and `testing` environments, `vite()` returns empty markup (`""`) when neither `public/hot` nor `public/build/manifest.json` exists so templates do not need conditional `has_assets` flags. In `production`/`staging`, a missing manifest raises `FileNotFoundError`.
- **Manifest caching:** outside `local`, the parsed manifest and the asset `version()` (also the Inertia version) are cached per `Vite` instance and revalidated with one `stat()` of `manifest.json` per call, so running `pnpm build` on a live server is picked up without a restart (open Inertia pages get a `409` and reload). While the build is replacing the file, pages keep using the last good manifest. With several servers, deploy the same build everywhere before switching traffic; `clear_cache()` forces a re-read.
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

`Head()` is an immutable fluent builder (`Head().title(...).description(...)`, not keyword arguments on `Head(...)`) for escaped `<head>` metadata (`title`, `description`, `canonical`, `robots`, `og`, `twitter`, `theme_color`, `icon`, `preload`, `feed`, `image`, `link`, `paginated`, `json_ld`, `error`). Text setters including `Head.description()` validate values with `guard_text()`, which rejects newlines (`\n`/`\r`) and control characters — collapse whitespace before passing multi-line text. `render()` returns the whole head as markup, and `tags()` returns one item per element:

```python
from karu.head import Head, jsonld
from karu.inertia import render
from karu.web import Request, Response


async def show_article(request: Request) -> Response:
    page_head = (
        Head()
        .title("Async Web Apps in Python")
        .description("How Karu pairs an ASGI spine with Pydantic and SQLAlchemy.")
        .canonical("https://example.com/articles/async-python")
        .json_ld(jsonld.article(headline="Async Web Apps in Python"))
    )
    return await render("Articles/Show", {"slug": "async-python"}, request=request, head=page_head)
```

`karu.head` also exports:

- Models & helpers: `HeadConfig`, `Feed`, `Icon`, `Image`, `Link`, `Preload`, `ThemeColor`, `apple_touch_icon`, `atom`, `rss`, `canonical_url`, `error_page`.
- Security guards: `guard_head`, `guard_text`, `guard_url`.
- `jsonld` module with Schema.org builders: `organization`, `website`, `article`, `breadcrumb_list`, `event`, `faq_page`, `product`.

In templates the `head` global is both callable (`head()` returns a fresh `Head`) and usable directly as a default `Head`, so `{% if head %}{{ head.render() }}{% endif %}` is safe on pages that did not pass `head`; a context variable named `head` always takes precedence over the global.

Configure defaults via `Options(head=HeadConfig(...))` or a lazy factory `Options(head=lambda cfg: HeadConfig(site_name=cfg.app.name, ...))`.

> **Feeds are discovery tags only:** `karu.head.rss()` and `karu.head.atom()` return `Feed` descriptors that emit HTML `<link rel="alternate">` tags — they are **not** RSS/Atom XML serializers. Because `ViewEngine` loads `.html`, `.jinja`, `.jinja2`, `.txt`, and compound `.html.jinja`/`.html.jinja2`/`.txt.jinja`/`.txt.jinja2` templates (HTML-first lookup, with HTML autoescaping disabled for `.txt*`, and `views.view()` rejecting plain-text templates for HTML responses), build XML feed bodies with stdlib `xml.etree.ElementTree` (or string assembly) and return them with `application/rss+xml` / `application/atom+xml` content types.

## Branding and Theming (`karu.brand`)

Configure application identity and semantic design tokens once in `app/bootstrap.py` with `Options(brand=...)` (accepting a `Brand` or a `Callable[[Config], Brand]`):

```python
from karu import Brand, Options
from karu.brand import ColorPair, ThemeTokens

options = Options(
    brand=Brand(
        name="Northstar",
        logo="/static/logo-light.svg",
        logo_dark="/static/logo-dark.svg",
        favicon="/static/favicon.svg",
        tokens=ThemeTokens(
            accent=ColorPair("#0f766e", "#2dd4bf"),
            radius="0.5rem",
        ),
    ),
)
```

What you leave out keeps its default: a blue-green accent on cool grays that passes WCAG level AA in light and dark.

- **CSP-safe stylesheet (`/_karu/theme.css`):** Karu pre-renders your tokens once at startup into `--karu-*` CSS custom properties (`--karu-bg`, `--karu-surface`, `--karu-surface-subtle`, `--karu-border`, `--karu-ink`, `--karu-ink-muted`, `--karu-accent`, `--karu-on-accent`, `--karu-danger`, `--karu-on-danger`, `--karu-danger-surface`, `--karu-success`, `--karu-success-surface`, `--karu-warning`, `--karu-warning-surface`, `--karu-field-border`, `--karu-accent-surface`, `--karu-accent-hover`, `--karu-focus`, `--karu-radius`, `--karu-font-sans`, `--karu-font-mono`) using CSS `light-dark()`. Link it in templates with `<link rel="stylesheet" href="{{ theme_stylesheet() }}">` (content-hashed `?v=...` URL with immutable caching and `X-Content-Type-Options: nosniff`; zero inline `<style>` tags required).
- **Calculated colors:** `--karu-field-border` (the edge of inputs), `--karu-accent-surface` (a tint, such as for the selected menu item), `--karu-accent-hover` and `--karu-focus` follow your other tokens. Set `field_border` or `accent_surface` in `ThemeTokens` to choose those two yourself.
- **Contrast:** with `APP_DEBUG=true`, `serve` logs `brand.low_contrast` for each pair of hex colors that is too hard to read, such as `on_accent` on `accent`. A single color string is used in light and dark, so an accent usually needs a `ColorPair`. In your own tests, assert that `karu.brand.contrast_problems(tokens)` is empty.
- **One token contract across surfaces:**
  - `karu.view` exposes `brand`, `theme_stylesheet()`, and `theme_mode()` as template globals.
  - `karu.head` inherits `site_name`, favicon / `apple-touch-icon`, and light/dark `<meta name="theme-color">` via `app.head_config` (used by `head()` in templates and Inertia pages without a custom `head=`) when `Options(brand=...)` is set; per-page `Head` calls always win.
  - Tailwind v4 apps (`starter/` and `karu new`) bridge `--karu-*` via `@theme inline` in `resources/css/app.css` (`bg-bg`, `bg-surface`, `text-ink`, `text-ink-muted`, `border-border`, `border-field-border`, `bg-accent`, `hover:bg-accent-hover`, `text-on-accent`, `bg-accent-surface`, `text-danger`, `bg-danger-surface`, and the same for `success` and `warning`). The same file styles plain elements that have no `class`: `<main>`, `<h1>`, links, labels, fields and buttons, plus messages with `role="alert"` or `role="status"`. So a form looks right before you style it, and an element with a class of its own starts from Tailwind's reset, apart from the focus outline and the placeholder color. The file belongs to your app: change or remove these rules as you like.
  - `karu new --ssr`, `karu-admin`, and Karu's built-in fallback error pages all consume the same `--karu-*` tokens automatically.
- **Zero-FOUC light/dark toggle (`ThemePreference`):** Register `ThemePreference()` on `stacks.web` (after `EncryptCookies()`, or exclude `THEME_COOKIE_NAME` via `EncryptCookies(except_=(THEME_COOKIE_NAME,))` if client code reads the cookie) and set `theme_cookie("light" | "dark" | "system")` on a response. Templates emit `data-theme="{{ theme_mode() }}"` on `<html>` with no inline script and proper `Vary: Cookie` caching.
- **Validation:** URLs (`logo`, `logo_dark`, `favicon`, `apple_touch_icon`) are checked with `guard_url()`, and all CSS colors, radii, and font stacks are validated against a strict safe-value grammar at startup.

## Inertia v3 (`karu.inertia`)

Register `InertiaMiddleware` on your `web` stack and return pages with `render()`:

```python
from karu.inertia import InertiaMiddleware, defer, render
from karu.web import Request, Response


async def dashboard(request: Request) -> Response:
    return await render("Dashboard", {"stats": defer(lambda: load_stats())}, request=request)
```

`render(component, props, *, request=None)` takes `request` as a keyword argument (not the first positional argument).

**Props are public.** The browser receives every prop in full, also what the page doesn't show. A database model as a prop sends all its columns except those marked `orm.HIDDEN`, and its loaded relations with theirs. Give the page a response model that names the fields it needs:

```python
from pydantic import BaseModel, ConfigDict


class TicketItem(BaseModel):
    """What the browser gets to see of a ticket."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str


async def index(request: Request) -> Response:
    async with db.session(read_only=True) as session:
        tickets = (await session.scalars(select(Ticket))).all()
    items = [TicketItem.model_validate(ticket) for ticket in tickets]
    return await render("Tickets/Index", {"tickets": items}, request=request)
```

A paginator does it with `page.map(TicketItem.model_validate)`. The same goes for `json_response()` and `created()`.

Key exports in `karu.inertia`:

- Core: `InertiaManager`, `InertiaMiddleware`, `Page`, `render`, `render_page`, `resolve_page_dict`, `location`, `validate_inertia_location`.
- Shared data & flash: `share`, `share_request`, `flash`, `clear_history`, `INERTIA_FLASH_KEY`, `INERTIA_SHARED_EXTRA_KEY`.
- Prop helpers: `lazy` (`LazyProp`), `optional` (`OptionalProp`), `always` (`AlwaysProp`), `defer` (`DeferProp`), `merge` (`MergeProp`), `deep_merge`, `once` (`OnceProp`), `scroll` (`ScrollProp`), `live` (`LiveProp`, `LIVE_EVENT_NAME`, `broadcast_live`).
- Infinite scroll: `scroll(value)` takes a `CursorPaginator`, `Paginator` or `SimplePaginator`, or a callable that returns one. `page_name` names the query parameter for the next page, by default `cursor` for a `CursorPaginator` and `page` for the others.
- Big integers: `preserve_big_integers` (`JS_MAX_SAFE_INT`).
- SSR & DevTools: `SSRClient`, `SSRResponse`, `DevToolsEntry`, `DevToolsRecorder`.

Configure via `INERTIA_ROOT_VIEW` (`"app"`), `INERTIA_SSR_ENABLED` (`False`), `INERTIA_SSR_URL` (`"http://127.0.0.1:13714/render"`), `INERTIA_SSR_TIMEOUT` (`2s`), `INERTIA_DEVTOOLS_HOSTS`, and `INERTIA_ENCRYPT_HISTORY` (unset; see *The Back button after a logout*).

- **Head tags:** pass `head=Head().title(...)` to `render()`. The tags are in the first HTML response, and later visits send them in the `head` prop, which `createInertiaApp({ serverHead: true })` (set in `resources/js/inertia.ts`) applies when the visit goes to another URL. After a visit that stays on the same URL, such as a form that redirects back, Inertia's client keeps the old tags; set a title that can change there with `<Head title={...}>` in the page component. `serverHead: true` is required: without it, Inertia's client removes these tags when it starts. In the root view print them with `{{ inertia_head }}`, not with `head.render()`, whose tags the client cannot update. The `head` prop is therefore reserved: rendering or sharing a prop with that name raises `ValueError`.
- **CSRF (`XSRF-TOKEN` cookie):** `StartSession` issues a readable `XSRF-TOKEN` cookie (matching the session CSRF token) on responses alongside `ValidateCSRFToken`, which verifies `X-CSRF-TOKEN`, `X-XSRF-TOKEN`, or `_token` form/JSON fields. On failure, `CSRFTokenMismatchError` carries header `X-CSRF-Error: token-mismatch` and returns HTTP `419` ("Page Expired"). With `InertiaMiddleware(render_errors=True)`, an Inertia form submission that has a form page to return to (`Referer` or session previous URL) instead redirects `303` back with a refreshed `XSRF-TOKEN` cookie, flashes `errors._csrf` (so Inertia keeps the form's typed input and skips `onSuccess`) and `flash.error` (shown by the scaffold's default `FlashBanner` layout in `resources/js/inertia.ts`, which also says when a visit can't reach the server).
- **Validation error bag shape:** Failed web validations flash errors into the shared `errors` prop shaped as `Record<string, string[]>` (each field maps to a list of error message strings). The scaffold's `resources/js/global.d.ts` tells `@inertiajs/core` so (`declare module "@inertiajs/core" { interface InertiaConfig { errorValueType: string[]; ... } }`), making `form.errors.email` a `string[]` (render `form.errors.email?.[0]`); `@inertiajs/core` is a direct dependency because pnpm only applies the augmentation then. It also types `flash` (`flashDataType`, with `error` and `status`). Add other flash keys and your shared props (`sharedPageProps`) to the same interface.
- **`InertiaMiddleware(render_errors=True)`** renders every `4xx` and `5xx` `HttpError` as the `Error` page (not form errors, or Inertia `419` CSRF expirations with a return URL, which go back to the form) for Inertia visits and HTML requests, keeping the error's headers (`X-CSRF-Error`, …) and `X-Karu-Reason`. Clients that expect JSON (`Accept: application/json`, non-Inertia XHR) still get the regular JSON error. Server errors are reported as usual, and your own `Errors(render=...)` runs first; the `Error` page (or `419` redirect back) is used when it returns `None`.
- **The Back button after a logout:** Inertia keeps the props of each page in the browser's history. The pages of a signed-in user (`auth.user()`) are encrypted there. The first page for someone else, or for nobody, throws the key away, so the Back button asks the server again. This works after a logout, an expired session or a deleted account, and it needs that page to be an Inertia page from the server: don't redirect a logout to a plain HTML page, or to one that `CacheHeaders` lets the browser reuse. Each browser tab has its own key, so a second tab keeps its pages until it is closed. Encryption needs `https`, or `localhost` in development. `INERTIA_ENCRYPT_HISTORY=true` encrypts every page (without `https` the client then can't navigate), `false` none, and `Page(encrypt_history=...)` decides for one page. `inertia.clear_history()` makes the next page throw the key away for another reason, such as a change of role.
- **Testing:** use `client.inertia().get(url)` (sends `X-Inertia` and the current `X-Inertia-Version`) or `client.inertia_headers()`; see `testing.md`.

### Realtime Live Props (`karu.inertia.live`)

Subscribe individual Inertia props to Karu Reverb channels so changes broadcast from handlers or background jobs make Inertia reload just those props:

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
    await broadcast_live("private-orders")
```

- `live(channel, value, *, event=LIVE_EVENT_NAME, throttle_ms=None)` renders like any other prop and tells the client which channels to listen on. `channel` is a name, a `Channel`, or a sequence of them, checked against Reverb's rules (1–200 ASCII characters, no `:`, whitespace or control characters). The client reloads the prop at most once per `throttle_ms`, by default once a second; `0` reloads on every event.
- `broadcast_live(channel, *, event=LIVE_EVENT_NAME, except_socket_id=None)` tells every page with a live prop on the channel to reload it. It goes through `karu.broadcast.broadcast()`, so `BroadcastFake`, the Reverb drivers, `to_others()` and database `after_commit` work as usual. The event carries no data: each client loads the prop itself, with its own permissions.
- Each event makes every viewer load the prop, which suits lists and counters that change now and then. When more than 20 people watch a channel on one server process, `karuLive` spreads their reloads over one to five seconds, and events that arrive meanwhile share a reload. Keep the prop's handler cheap and free of side effects.
- To reload on your own broadcast events, pass the event's name: `live("private-orders", load_orders, event="order.shipped")`.

On the client, live props are part of Inertia. `resources/js/lib/karuLive.ts` in the starter template connects them to Reverb, and `resources/js/app.tsx` turns it on:

```tsx
createInertiaApp({
  live: karuLive(), // or karuLive({ url: "wss://ws.example.com/ws", authEndpoint: "/broadcasting/auth" })
  serverHead: true,
  // ...
});
```

It opens one socket while the page has live props, reconnects with a growing delay, and reloads the live props after a lost connection comes back. The app needs a Reverb WebSocket route at `/ws`, and `karu.broadcast.routes(router)` in the web group for `private-` and `presence-` channels; see [Realtime, WebSockets & Broadcasting](realtime.md).

For your own events, presence and pushed notifications, use the [JavaScript client](realtime.md#javascript-client), which shares this socket. An app made with an older version needs `karuLive.ts`, `karuSocket.ts` and `karuChannels.ts` from a new app's `resources/js/lib/`.

## Server-side rendering for React

A React app from `karu new` can render its pages on the server, so that visitors and search engines get the HTML at once. It is off until you ask for it, and needs Node.js on the server.

```bash
pnpm run build:ssr   # public/build for the browser, build/ssr/ssr.js for the server
pnpm run ssr         # the renderer, on 127.0.0.1:13714
```

Set `INERTIA_SSR_ENABLED=true` and start the app. In production, run `pnpm run ssr` as a second long-running process beside the web server, and restart it after each build. It renders whatever it is sent, so keep it on `127.0.0.1` or a private network. To move it, set `SSR_HOST` / `SSR_PORT` in the renderer's environment and `INERTIA_SSR_URL` in the app's. The built file holds React's production build and everything else it imports.

`resources/js/ssr.tsx` renders, `resources/js/app.tsx` hydrates, and `resources/js/inertia.ts` holds what both must agree on. A page must render the same HTML in both places: don't read `window`, `document`, `localStorage`, the current time or the browser's time zone while rendering. Do that in an effect.

If the renderer is down, the page renders in the browser and a warning is logged. After three requests in a row without an answer, pages skip SSR for 30 seconds, so a hung renderer doesn't delay each of them by `INERTIA_SSR_TIMEOUT`.

## Scaffolding New Apps (`karu new`)

Generate a full-stack Karu + Inertia + React + Vite + Tailwind project, a headless JSON API (`--api`), or a pure-Python Jinja2 SSR app (`--ssr`):

```bash
karu new my-app
karu new my-app --ssr
karu new my-app --auth                    # with sign-up, login and password reset; also with --ssr
karu new my-app --api
karu new my-app --dir=/path/to/parent --force
karu new my-api --api --db=postgres --redis
karu new my-app --no-git                  # don't run `git init`
karu new my-app --karu-source=git+https://github.com/<owner>/karu.git@main
```

**Installing karu.** When `karu new` runs from a source checkout (`--karu-source=auto`, the default), it writes `[tool.uv.sources] karu = { path = "<karu checkout>/packages/karu", editable = true }` (relative when the app lives inside the checkout); when run from an installed package, it installs `karu` from PyPI. `--karu-source` also accepts a path to a karu checkout, `git+<url>[@<rev>]` (with `subdirectory = "packages/karu"`) or `pypi` (no source override). The printed next steps (`uv sync`, `migrate`, `serve`, `pytest`) then work as-is. `karu new` also runs `git init`, unless the app is inside a repository already.

**Generated `pyproject.toml`.** Dependencies are `karu[<db>,schedule[,redis]]` from `--db=sqlite|postgres` (default `sqlite`) and `--redis`. `.env` and `.env.example` set `DB_URL` for either database, so that `/ready` checks it. With `--redis` they set `REDIS_URL`, `QUEUE_DRIVER`, `CACHE_DRIVER` and `BROADCAST_DRIVER`, so jobs wait until `queue:work` runs them. An `--api` app also sets `OPENAPI_ENABLED=true`. The dev group adds `karu[testing]` (Faker for factories; `karu[sqlite,testing]` for PostgreSQL apps, whose tests run on SQLite unless told otherwise), pytest, ruff and ty. It carries pytest, ruff lint rules and `[tool.ty.environment] root = ["."]`, so `ruff check`, `ty check` and `pytest` work standalone *and* inside another workspace (the app's `app` package never resolves to someone else's).

Every scaffold uses the same folders (see [Application layout](structure-and-config.md#application-layout)), with registry tuples such as `MIGRATIONS`, `COMMANDS` and `JOBS` that the `make:*` commands extend, and `create_options(env: Env | None = None)` passing `base_path=APP_ROOT` (so `.env` is read from the app even when run from elsewhere).

**Inertia scaffold wiring.** The default web stack is `EncryptCookies()`, `StartSession()`, `InertiaMiddleware(render_errors=True)` (renders `resources/js/pages/Error.tsx`, also used by the 404 fallback), an app-level `ShareInertiaProps` middleware, `SetLocale()` (see [Localization](localization.md)) and `ValidateCSRFToken()`. `ShareInertiaProps` (`app/middleware.py`) shares `auth.user` lazily via `inertia.share_request("auth", fn)` — callables are evaluated per request when the page renders, after inner middleware such as `Authenticate()` has bound the user. A sample `POST /greetings` (`greetings.store`) shows `inertia.flash()` + 303 redirect, and the app ships a `users` migration, a `User` model and `Options(users=ModelUsers(User, ...))`. Inertia's client echoes the `XSRF-TOKEN` cookie as `X-XSRF-TOKEN`; in tests do the same (`headers={"X-XSRF-TOKEN": client.cookies["XSRF-TOKEN"]}`).

`karu.scaffold` exports `APP_NAME_RE`, `NewCommand`, and `scaffold_app` (accepting `api=True` or `ssr=True`, mutually exclusive, and `auth=True` for all but `api`). The default template includes `main.py`, `app/bootstrap.py`, `app/routes/`, `app/handlers/`, `app/services.py`, `app/commands/`, `app/events/`, `app/listeners/`, `app/jobs/`, `resources/views/app.html`, `resources/js/app.tsx`, `resources/js/pages/Welcome.tsx`, `resources/js/pages/Error.tsx`, `app/middleware.py`, `app/models/user.py`, `app/database/`, `resources/css/app.css`, `vite.config.ts`, `tsconfig.json`, `package.json`, `pyproject.toml`, `.env.example`, `README.md`, `AGENTS.md`, `CLAUDE.md`, `tests/conftest.py`, a file in `tests/feature/` for each handler, `tests/test_standards.py`, and the guides for coding agents in `.agents/skills/`. `--api` and `--ssr` apps have those guides too, without the one about React; `--ssr` emits a pure-Python layout with `EncryptCookies`, `StartSession`, `ValidateCSRFToken`, `HeadConfig`, `public_asset_handler()`, and Jinja2 templates in `resources/views/`.
