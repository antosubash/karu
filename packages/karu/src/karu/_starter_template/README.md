# {{app_name}}

Full-stack application built with Karu, Inertia v3, React, Vite, and Tailwind CSS.

## Quick Start

```bash
uv sync
pnpm install
pnpm run build
uv run python main.py migrate
uv run python main.py serve --reload
```

The app is installable and has a page for when there is no connection: `pwa=PWA()` in
`app/bootstrap.py` and `pwa_head()` in `resources/views/app.html`. See the guide `pwa.md`.

## Server-side rendering

Pages render in the browser unless you turn this on. With it, visitors and search engines get
the page's HTML at once, and React then hydrates it.

```bash
pnpm run build:ssr                 # the browser assets and build/ssr/ssr.js
pnpm run ssr                       # the renderer, on 127.0.0.1:13714; keep it running
```

Set `INERTIA_SSR_ENABLED=true` in `.env` and restart the app. Run `build:ssr` again, and restart
the renderer, after changing a page. If the renderer is down, pages render in the browser.
Code that pages run while rendering must not use `window`, `document` or `localStorage`.

## Common Commands

```bash
uv run python main.py migrate         # Run database migrations
uv run python main.py serve --reload  # Start the server, restarting on code changes
uv run python main.py route:list      # Inspect registered routes
uv run pytest                         # Run the test suite
pnpm run dev                          # Run Vite dev server with HMR
pnpm run build                        # Build frontend assets into public/build
```
