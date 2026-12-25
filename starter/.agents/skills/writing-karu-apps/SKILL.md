---
name: writing-karu-apps
description: Build and structure Karu v0.2.1 apps with explicit Options, zero global state, lean handlers, bundled docs lookup, and CLI commands.
---

# Writing Karu Apps (`v0.2.1`)

Always consult the bundled, version-matched documentation before inventing APIs:

```bash
uv run python -c "from karu.docs import docs_dir; print(docs_dir())"
uv run python -c "from karu.docs import read_doc; print(read_doc('structure-and-config.md'))"
```

Key guides in `karu.docs`: `documentation.md`, `structure-and-config.md`, and `http-and-routing.md`.

## Core Rules

- **Zero global mutable state:** Each HTTP request, queued job, console command, scheduled task, and test client runs inside an isolated `ContextVar`-backed `UnitScope` with separate `_tx_scope` and copy-on-write log attributes. Never call `structlog.configure()`, `trace.set_tracer_provider()`, or `load_dotenv()`.
- **Explicit `Options` wiring:** Declare routes, middleware, drivers, migrations, seeders, commands, listeners, jobs, ticks, schedule, packages, and services on `karu.Options`. `App(options)` aggregates all boot errors into one `StartupError`.
- **Lean handlers:** Keep handlers as thin `async def handler(request: Request) -> Response` functions that validate input, delegate business logic to domain modules/services, and return `karu.web` responses (`json_response`, `created`, `no_content`, `text`, `html`, `redirect`, `back`, `event_stream`; `abort(status)` raises an `HttpError` and goes through `Errors(render=...)`).
- **Modular plugins:** Bundle reusable features as `Package` classes implementing `register(self, r: Registrar) -> None`.
- **Strict Starlette boundary:** Never use `BaseHTTPMiddleware` or `StaticFiles`; use Karu's pure ASGI `Kernel`, `Router`, and explicit route handlers. Gate feature-flagged routes with `karu.feature.RequireFeature(*features, scope=..., status=404)`.
- **No optional imports at core import time:** Optional extras (`db`, `sqlite`, `postgres`, `redis`, `storage`, `mail`, `schedule`, `bcrypt`, `otel`, `testing`) are imported lazily.

## Starter Layout

```text
main.py                    # CLI / uvicorn entrypoint
app/
  bootstrap.py             # create_options(env: Env | None = None) -> Options
  routes/                  # web.py, api.py, channels.py: one register() function each
  handlers/                # one module per resource (index, show, store, ...)
  models/                  # SQLAlchemy models (karu.orm) and their policies
  services.py              # shared clients, built once: Services.build(env), services()
  middleware.py            # props shared with every Inertia page (scaffolded apps)
  commands/                # COMMANDS tuple, plus schedule.py
  jobs/                    # JOBS tuple
  events/, listeners/      # event dataclasses; LISTENERS tuple of (Event, listener)
  database/
    migrations/            # MIGRATIONS tuple, forward-only
    seeders/               # SEEDERS tuple
    factories/             # Factory definitions
resources/
  views/app.html           # Jinja2 root shell
  js/app.tsx, pages/       # React + Inertia v3 frontend
  js/global.d.ts           # Inertia TypeScript type augmentations
  js/lib/karuLive.ts       # Connects Inertia live props to Reverb
  css/app.css              # Tailwind CSS entry
public/build/              # Vite build manifest & assets
tests/                     # conftest.py (client fixture) and feature/ (scaffolded apps)
vite.config.ts             # React + Tailwind + karuHotFilePlugin()
```

The `building-modules` skill has the standard shape of each of these files, with examples, and `tests/test_standards.py` checks it. Every class the app runs must be listed in its tuple; nothing is discovered by scanning. `make:command`, `make:job`, `make:listener`, `make:seeder`, `make:workflow` and `make:migration` list new ones for you, and `make:model` exports the model. When an operation does not fit the standard handler actions, add a sub-resource module (`published_posts.store`) instead of a new verb. Put reusable multi-step operations in plain functions under `app/actions/`.

Note: read env snapshots with `karu.config.read_env()` or `read_testing_env({...})`; do not mutate `os.environ`.

## App & CLI Commands

**Standalone (`karu` CLI, no `App` required):**

- `help [command]`, `list`, `info`, `docs:search <query> [--limit=<n>]`
- `key:generate [--show] [--env-file=<path>]`
- `new <name> [--dir=<path>] [--force] [--api | --ssr] [--db=sqlite|postgres] [--redis] [--karu-source=auto|pypi|<path>|git+<url>]` — uses PyPI when installed as a package, or writes `[tool.uv.sources]` when run from a checkout

**App commands (via `python main.py <cmd>` / `App` console):**

- Core & frontend: `docs:search <query> [--limit=<n>]`, `route:list`, `openapi:export [-o|--output=<path>] [--title=<title>] [--version=<version>]`, `serve`, `reverb:start [--host=<host>] [--port=<port>] [--path=<ws_path>]`, `vendor:publish [--namespace=<ns>] [--force]`, `event:list`, `cache:clear [store]`, `cache:prune [store]`, `feature:purge [names...]`, `search:import`, `search:flush`, `search:status`
- Database (when `sqlalchemy` is installed): `migrate`, `migrate:status`, `migrate:check`, `migrate:fresh --force`, `schema:dump [--stdout] [--output=<path>]`, `db:seed [--force] [--seeder=<name>] [--mute-events]`
- Queues, workflows & scheduler: `queue:work`, `queue:failed`, `queue:show`, `queue:retry`, `queue:forget`, `queue:flush`, `queue:clear`, `make:job`, `workflow:list`, `workflow:inspect`, `workflow:cancel`, `workflow:retry`, `workflow:recover`, `workflow:prune`, `schedule:list`, `schedule:run`, `schedule:work`

- Generators: `make:model <Name> [field:type ...] [-m] [-f]`, `make:migration <name> [field:type ...]` (infers `create_<table>`/`add_<col>_to_<table>`, appends to `MIGRATIONS`), `make:handler`, `make:test`, `make:event`, `make:listener <Name> --event=<Event>`, `make:command`, `make:seeder`, `make:notification`, `make:workflow`, `make:mail`, `make:policy` (app-relative output, `--force` to overwrite), and `make:package`, which writes a new folder beside the app and never overwrites one

Use `--isolated` (or `--isolated=<exit_code>`) on commands that require a cache-backed lock. Unknown options are errors (did-you-mean); in production without a TTY, confirmation prompts refuse — pass `--force`. `.env` is read from the app root (`Options(base_path=...)`, defaulted by `karu.run()`), and `python main.py info` shows which file was loaded.
