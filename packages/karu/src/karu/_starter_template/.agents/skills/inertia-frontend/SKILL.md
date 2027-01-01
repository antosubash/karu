---
name: inertia-frontend
description: Build Karu frontends with sync Jinja2 views, Vite + karuHotFilePlugin, karu.head/JSON-LD, and Inertia v3 middleware, props, flash, and SSR.
---

# Inertia Frontend

Locate the bundled guide for full reference:

```bash
uv run python main.py docs:search "inertia"
uv run python -c "from karu.docs import docs_dir; print(docs_dir())"
```

Read `frontend-and-inertia.md` and `theming.md` (`custom-theme.md` for a look of your own) inside `docs_dir()` (`karu.docs`). For Jinja2 templates, SEO head tags, and `karu.i18n` translations see the `views-and-localization` skill; for Reverb channels and broadcasting see `realtime-and-broadcasting`.

## Sync Jinja2 Views (`karu.view`)

Karu uses Jinja2 with **sync rendering (`enable_async=False`)** via `app.views` (`ViewEngine`):

- Methods: `register_namespace(ns, path)`, `register_function(name, fn)`, `share(key, value)`, `share_request(fn)`, `exists(name)`, `render(name, context)`, `view(name, context)`.
- Publish package views/assets with `vendor:publish [--namespace=<ns>] [--force]`; the published copies replace the package's files.
- Configured by `VIEWS_PATH` (default `"resources/views"`) and `PUBLIC_PATH` (default `"public"`).

## Vite Integration (`karu.vite`) & `karuHotFilePlugin`

`app.vite` (`Vite`) reads `public/build/manifest.json` in production and enables HMR only when `public/hot` is present in local dev (`APP_ENV == "local"`). Key methods: `is_hmr`, `manifest()`, `clear_cache()`, `version()`, `react_refresh()`, `tags(*entrypoints)`.

In `vite.config.ts`, `karuHotFilePlugin()` writes `public/hot` (the dev server's real origin + base, e.g. `http://127.0.0.1:5173/build/`, so `pnpm dev --port 8123` just works) on dev server listen and removes it cleanly on close/`SIGINT`/`SIGTERM`. Run the Python server with `APP_ENV=local` for HMR. In production the manifest is re-read when `public/build/manifest.json` changes, so `pnpm build` needs no restart.

```ts
export default defineConfig({
  base: "/build/",
  plugins: [react(), tailwindcss(), karuHotFilePlugin()],
  build: {
    outDir: "public/build",
    manifest: "manifest.json",
    emptyOutDir: true,
    rollupOptions: { input: "resources/js/app.tsx" },
  },
});
```

## Head Tags & JSON-LD (`karu.head`)

Use `Head` for escaped `<head>` metadata (`title`, `description`, `canonical`, `robots`, `og`, `twitter`, `theme_color`, `icon`, `preload`, `feed`, `image`, `link`, `paginated`, `json_ld`, `error`, `render`, `tags`). Pass it as `render(..., head=Head().title(...))`; with `serverHead: true` in `resources/js/inertia.ts`, later visits update the document's head too. The prop name `head` is reserved for this.

- Security guards: `guard_head`, `guard_text`, `guard_url`.
- Structured data (`karu.head.jsonld`): `organization`, `website`, `article`, `breadcrumb_list`, `event`, `faq_page`, `product`.

## Branding & Mobile-First Tokens (`karu.brand`)

Configure identity and semantic tokens once in `app/bootstrap.py` via `Options(brand=Brand(..., tokens=ThemeTokens(...)))` (or a `Callable[[Config], Brand]`):

- Karu serves `/_karu/theme.css?v=<hash>` with `--karu-*` CSS custom properties (`light-dark()`) — link it with `{{ theme_stylesheet() }}` (CSP-safe, immutable cache).
- `resources/css/app.css` bridges `--karu-*` into Tailwind v4 via `@theme inline` (`bg-bg`, `bg-surface`, `bg-surface-subtle`, `border-border`, `text-ink`, `text-ink-muted`, `bg-accent`, `text-on-accent`, `text-danger`, `bg-danger-surface`, `border-field-border` for field borders). Prefer these semantic utilities over hardcoded palette colors so one `Brand` change themes the app, `karu-contrib[admin]`, the pages of `karu-contrib[teams]`, and error pages together. Elements without a `class` (`<main>`, `<h1>`, `<label>`, fields, `<button>`, and messages with `role="alert"` or `role="status"`) are styled already, so leave the class out unless you want another look. A button that isn't the main action takes `className="secondary"`, and one that deletes `className="danger"`. Show an error under its field with `role="alert"` and an `id`, and give the field `aria-invalid` and `aria-describedby`.
- Keep pages mobile-first: `viewport-fit=cover`, `min-h-dvh`, `text-base sm:text-sm` inputs (prevents iOS auto-zoom), `min-h-11` touch targets, and logical RTL classes (`ms-`, `me-`, `ps-`, `pe-`).
- For explicit light/dark user switching without FOUC or inline scripts, register `ThemePreference()` and set `theme_cookie("light" | "dark" | "system")`.

### Rules for Every Page You Design

- Take colors from the tokens, by their job: `accent` for links and the one main button, `danger` for errors and deleting, `ink-muted` for less important text. Never write color values in a template or component.
- Give `accent` a `ColorPair` and set `on_accent` with it. Test that `karu.brand.contrast_problems(tokens)` is empty. Text needs 4.5:1, field borders and focus outlines 3:1. Colors Karu calculates, such as an unset `field_border`, aren't checked.
- Give every field a visible `<label>`, 16px text on phones, and the `field-border` color. Show its error next to it with `aria-invalid` and `aria-describedby`, and keep what was typed.
- Never show a state by color alone, and never remove the focus outline without a new one of at least 2px.
- Main controls are at least 44px high, phones get a margin at the edges, and spacing uses logical sides (`margin-inline-start`, `ms-4`) for right-to-left languages.

## Inertia v3 (`karu.inertia`)

Attach `InertiaMiddleware(render_errors=True)` on the `web` stack and return pages with `await render(component, props, request=request)`:

```python
from karu.inertia import InertiaMiddleware, defer, flash, render
from karu.web import Request, Response


async def dashboard(request: Request) -> Response:
    return await render("Dashboard", {"stats": defer(lambda: load_stats())}, request=request)
```

- Props are public: pass a response model with the fields the page needs, not a database model, which sends every column that isn't `orm.HIDDEN`.
- Initial HTML responses embed the page payload in `<script data-page="app" type="application/json">...</script>` (escaped safely via `html_safe_json_dumps()`).
- Prop helpers: `lazy`, `optional`, `always`, `defer`, `merge`, `deep_merge`, `once`, `scroll` (takes a cursor or offset paginator, or a callable returning one), `live` (`LiveProp`, `LIVE_EVENT_NAME`, `broadcast_live`), plus `preserve_big_integers` (`JS_MAX_SAFE_INT`).
- TypeScript: Karu's `errors` prop is `Record<string, string[]>`; `resources/js/global.d.ts` augments `@inertiajs/core` (`errorValueType: string[]`), so render `form.errors.email?.[0]`. Add `sharedPageProps` and more `flashDataType` keys than `error` and `status` there.
- `render_errors=True` renders the `Error` page for HTML/Inertia requests but keeps JSON errors (and `X-Karu-Reason`) for JSON clients.
- Shared data & errors/flash: `share`, `share_request`, `flash` (`INERTIA_FLASH_KEY`), `location` (`validate_inertia_location`). Ordinary validation errors redirect `303` and flash the `errors` prop when a session is attached and the request does not expect JSON (otherwise JSON/Precognition requests return `422`).
- History: the pages of a signed-in user are encrypted in the browser's history and unreadable after a logout, if the logout leads to an Inertia page.
- SSR & DevTools: Configure via `INERTIA_ROOT_VIEW` (`"app"`), `INERTIA_SSR_ENABLED`, `INERTIA_SSR_URL` (`"http://127.0.0.1:13714/render"`), `INERTIA_SSR_TIMEOUT`, `INERTIA_DEVTOOLS_HOSTS`, and `INERTIA_ENCRYPT_HISTORY`. `SSRClient` renders server-side HTML when enabled.
- Realtime live props: wrap props with `karu.inertia.live(channel, value, *, event=LIVE_EVENT_NAME, throttle_ms=None)` and make open pages reload them with `await karu.inertia.broadcast_live(channel, *, event=LIVE_EVENT_NAME, except_socket_id=None)`. The client needs no code in the page: `createInertiaApp({ live: karuLive() })` in `resources/js/app.tsx` (from `resources/js/lib/karuLive.ts`) listens on Reverb at `/ws`.
- Your own events, presence and pushed notifications in the browser: `karuChannels()` from `resources/js/lib/karuChannels.ts` (`.channel()`, `.private()`, `.presence()`, `.notifications(userId)`), called from an effect, with `.leave()` in its cleanup. Don't open your own WebSocket. See `realtime.md`.
- Server-side rendering: `resources/js/ssr.tsx` renders pages on the server and `resources/js/app.tsx` hydrates them. Options that both need go in `resources/js/inertia.ts`. Don't use `window`, `document` or `localStorage` while a page renders, only in effects and event handlers, and render the same thing on both sides. The commands are in `README.md`.

## Installable App (`karu.pwa`)

`Options(pwa=PWA())` in `app/bootstrap.py` and `{{ pwa_head() }}` after `{{ inertia_head }}` in `resources/views/app.html`. In React, read `usePwa()` from `resources/js/hooks/usePwa.ts` (`online`, `canInstall`, `installByHand`, `installed`, `install()`), never `window.karuPwa` at module load. See `pwa.md` in `karu.docs`.

## Localization (`karu.i18n`)

Read `localization.md` in `docs_dir()` before translating anything.

- Translation files need the `karu[i18n]` extra.
- Mark text with `_("Hello {name}", name=name)` (`from karu.i18n import gettext as _`) in Python and Jinja, and with `useI18n()` from `resources/js/hooks/useI18n.ts` in React: `_("Hello {name}", { name })`. Pass the text itself, never an f-string or a template string with values. Use `ngettext` for counts.
- Module-level constants need `gettext_noop("...")`, then `_()` where the text is shown.
- After changing text, run `i18n:extract`, translate the new entries in `locales/<locale>/LC_MESSAGES/*.po`, and run `i18n:check`.
