# Frontend and Inertia

## Sync Jinja2 Views (`karu.view`)

Karu renders templates synchronously with Jinja2 (`enable_async=False`) via `ViewEngine` (accessible on `app.views()`):

- Methods: `register_namespace(ns, path)`, `register_function(name, fn)`, `share(key, value)`, `share_request(fn)`, `exists(name)`, `render(name, context)`, `view(name, context)`.
- Top-level helpers: `view`, `share`, `vendor_asset`, `VendorAssets`, `ViewNotFoundError`.
- Package publishing: `vendor:publish [--namespace=<ns>] [--force]` (`VendorPublishCommand`).

Configure directories with `VIEWS_PATH` (default `"resources/views"`) and `PUBLIC_PATH` (default `"public"`).

## Vite Integration (`karu.vite`)

`Vite` (`app.vite()`) resolves assets from `public/build/manifest.json` in production and switches to HMR when `public/hot` exists locally:

- Properties / methods: `is_hmr`, `manifest()`, `clear_cache()`, `version()`, `react_refresh()`, `tags(*entrypoints)`.

In the scaffolded starter template (`vite.config.ts`), `karuHotFilePlugin()` writes `public/hot` when the Vite dev server starts and removes it cleanly on close/`SIGINT`/`SIGTERM`:

```ts
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { defineConfig } from "vite";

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

## Head Tags and JSON-LD (`karu.head`)

`Head` builds escaped `<head>` metadata (`title`, `description`, `canonical`, `robots`, `og`, `twitter`, `theme_color`, `icon`, `preload`, `feed`, `image`, `link`, `paginated`, `json_ld`, `error`, `render`).

`karu.head` also exports:

- Models & helpers: `HeadConfig`, `Feed`, `Icon`, `Image`, `Link`, `Preload`, `ThemeColor`, `apple_touch_icon`, `atom`, `rss`, `canonical_url`, `error_page`.
- Security guards: `guard_head`, `guard_text`, `guard_url`.
- `jsonld` module with Schema.org builders: `organization`, `website`, `article`, `breadcrumb_list`, `event`, `faq_page`, `product`.

## Inertia v3 (`karu.inertia`)

Register `InertiaMiddleware` on your `web` stack and return pages with `render()`:

```python
from karu.inertia import InertiaMiddleware, defer, render
from karu.web import Request, Response


async def dashboard(r: Request) -> Response:
    return render(
        r,
        "Dashboard",
        {
            "stats": defer(lambda: load_stats()),
        },
    )
```

Key exports in `karu.inertia`:

- Core: `InertiaManager`, `InertiaMiddleware`, `Page`, `render`, `render_page`, `resolve_page_dict`, `location`, `validate_inertia_location`.
- Shared data & flash: `share`, `share_request`, `flash`, `INERTIA_FLASH_KEY`, `INERTIA_SHARED_EXTRA_KEY`.
- Prop helpers: `lazy` (`LazyProp`), `optional` (`OptionalProp`), `always` (`AlwaysProp`), `defer` (`DeferProp`), `merge` (`MergeProp`), `deep_merge`, `once` (`OnceProp`), `scroll` (`ScrollProp`).
- Big integers: `preserve_big_integers` (`JS_MAX_SAFE_INT`).
- SSR & DevTools: `SSRClient`, `SSRResponse`, `DevToolsEntry`, `DevToolsRecorder`.

Configure via `INERTIA_ROOT_VIEW` (`"app"`), `INERTIA_SSR_ENABLED` (`False`), `INERTIA_SSR_URL` (`"http://127.0.0.1:13714/render"`), `INERTIA_SSR_TIMEOUT` (`2s`), `INERTIA_DEVTOOLS_HOSTS`, and `INERTIA_ENCRYPT_HISTORY` (`False`).

## Scaffolding New Apps (`karu new`)

Generate a full-stack Karu + Inertia + React + Vite + Tailwind project:

```bash
karu new my-app
karu new my-app --dir=/path/to/parent --force
```

`karu.scaffold` exports `APP_NAME_RE`, `NewCommand`, and `scaffold_app`. The generated app includes `main.py`, `app/bootstrap.py`, `app/routes.py`, `app/handlers/welcome.py`, `resources/views/app.html`, `resources/js/app.tsx`, `resources/js/pages/Welcome.tsx`, `resources/css/app.css`, `vite.config.ts`, `tsconfig.json`, `package.json`, `pyproject.toml`, and `.env.example`.
