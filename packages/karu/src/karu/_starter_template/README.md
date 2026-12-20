# {{app_name}}

Full-stack application built with Karu, Inertia v3, React, Vite, and Tailwind CSS.

## Quick Start

```bash
uv sync
pnpm install
pnpm run build
uv run python main.py migrate
uv run python main.py serve
```

## Common Commands

```bash
uv run python main.py migrate         # Run database migrations
uv run python main.py serve           # Start the HTTP server (http://127.0.0.1:8000)
uv run python main.py route:list      # Inspect registered routes
uv run pytest                         # Run the test suite
pnpm run dev                          # Run Vite dev server with HMR
pnpm run build                        # Build frontend assets into public/build
```
