---
name: writing-karu-apps
description: Build and structure Karu apps with explicit Options, zero global state, lean handlers, skill/doc finder, bundled docs lookup, CLI commands, and production wiring.
---

# Writing Karu Apps

Always consult the bundled, version-matched documentation before inventing APIs:

```bash
uv run python main.py docs:search "<topic>"
uv run python -c "from karu.docs import docs_dir; print(docs_dir())"
uv run python -c "from karu.docs import read_doc; print(read_doc('documentation.md'))"
```

Key guides in `karu.docs`: `documentation.md`, `getting-started.md`, `structure-and-config.md`, `http-and-routing.md`, `deployment-and-observability.md`, and `cli-and-reference.md`.

## Finding What You Need (Skills & Docs Map)

| Working on… | Load this skill (`.agents/skills/`) | Read in `karu.docs` |
| --- | --- | --- |
| New feature, file shape, `test_standards.py` | `building-modules` (`examples.md`) | `getting-started.md`, `structure-and-config.md` |
| Routes, handlers, middleware, OpenAPI, signed URLs | `writing-karu-apps` | `http-and-routing.md` |
| Database queries, migrations, ORM models, factories | `database-and-models` | `database-and-migrations.md`, `models-and-factories.md` |
| Validation, uploads, sessions, CSRF, cache, rate limits, auth | `validation-and-auth` | `validation-and-security.md`, `authentication.md` |
| Jinja2 views, static files, SEO head/JSON-LD, i18n | `views-and-localization` | `frontend-and-inertia.md`, `theming.md`, `localization.md` |
| Inertia v3, React, Vite, SSR, live props *(React apps)* | `inertia-frontend` | `frontend-and-inertia.md`, `theming.md` |
| WebSockets, Reverb channels, presence, broadcasting | `realtime-and-broadcasting` | `realtime.md` |
| Events, tasks/ticks, queues, workflows, scheduler, storage, HTTP, mail, notifications, flags, search | `queues-and-integrations` | `async-and-operations.md`, `workflows.md`, `integrations-and-io.md` |
| Pydantic AI agents, streaming chat, saved conversations | `ai-agents` | `ai.md` |
| Tests, `TestClient`, `RefreshDatabase`, 13 fakes, contracts | `testing-karu-apps` | `testing.md` |
| Reusable `karu-<name>` package | `building-packages` (`example.md`) | `structure-and-config.md` |
| Production deploy, probes, logs, metrics, tracing, CLI/env, `karu-contrib[admin]` | `writing-karu-apps` | `deployment-and-observability.md`, `cli-and-reference.md` |

## Core Rules

- **Zero global mutable state:** Each HTTP request, queued job, console command, scheduled task, and test client runs inside an isolated `ContextVar`-backed `UnitScope` with separate `_tx_scope` and copy-on-write log attributes. Never call `structlog.configure()`, `trace.set_tracer_provider()`, or `load_dotenv()`.
- **Explicit `Options` wiring:** Declare routes, middleware, drivers, migrations, seeders, commands, listeners, jobs, ticks, schedule, workflows, packages, and services on `karu.Options`. `App(options)` aggregates all boot errors into one `StartupError`.
- **Installable app:** `Options(pwa=PWA())` in `app/bootstrap.py` and `{{ pwa_head() }}` in each layout make the app installable, with the brand's name, colors and icons, and an offline page. New apps with pages have both; `--api` apps don't need them. See `pwa.md`.
- **Lean handlers:** Keep handlers as thin `async def handler(request: Request) -> Response` functions that validate input, authorize, act, and return `karu.web` responses (`json_response`, `created`, `no_content`, `text`, `html`, `redirect`, `redirect_route`, `back`, `stream`, `event_stream`; `abort(status)` raises an `HttpError` and goes through `Errors(render=...)`).
- **Modular plugins:** Bundle reusable features as `Package` classes implementing `register(self, r: Registrar) -> None`. Official contrib modules live in `karu-contrib` (`karu-contrib[admin]` for `/admin` + operational monitoring, `karu-contrib[analytics]` for page-visit and operational analytics, `karu-contrib[content]` for collections/feeds/newsletter at `/content-studio`, `karu-contrib[ml]` for model serving, `karu-contrib[monitor]` for activity/health inspection, `karu-contrib[pages]` for `/builder` visual page builder/CMS, `karu-contrib[sharing]` for row-level resource sharing, and `karu-contrib[teams]` for roles, teams, and invitations). Use these before writing your own. Multiple `Errors(report=...)` hooks run isolated; `Errors(render=...)` runs app-first then packages in registration order.
- **Strict Starlette boundary:** Never use `BaseHTTPMiddleware` or `StaticFiles`; use Karu's pure ASGI `Kernel`, `Router`, and explicit route handlers. Gate feature-flagged routes with `karu.feature.RequireFeature(*features, scope=..., status=404)`.
- **Optional extras (lazy imports):** `sqlite`, `postgres`, `db`, `redis`, `storage`, `mail`, `webhooks`, `schedule`, `bcrypt`, `social`, `i18n`, `testing`, `ai`, `otel`.
- **Time & env:** Always read current time via `karu.dates.now()`, and read env snapshots via `karu.config.read_env()` / `read_testing_env({...})` or `r.env` — never mutate `os.environ`.

## Starter Layout

```text
main.py                    # CLI / uvicorn entrypoint
app/
  bootstrap.py             # create_options(env: Env | None = None) -> Options, create_app()
  routes/                  # web.py, api.py, channels.py: one register() function each
  handlers/                # one module per resource (index, show, store, ...)
  models/                  # SQLAlchemy models (karu.orm) and their *_policy.py policies
  actions/                 # reusable multi-step async functions
  services.py              # shared clients, built once: Services.build(env), services()
  middleware.py            # props shared with every Inertia page (React apps)
  commands/                # COMMANDS tuple, plus schedule.py
  jobs/                    # JOBS tuple
  events/, listeners/      # event dataclasses; LISTENERS tuple of (Event, listener)
  database/
    migrations/            # MIGRATIONS tuple, forward-only
    seeders/               # SEEDERS tuple
    factories/             # Factory definitions
resources/                 # views/, js/ (React + Inertia v3), css/
locales/                   # gettext .po files when using karu[i18n]
public/build/              # Vite build manifest & assets
tests/                     # conftest.py, test_standards.py, feature/
```

The `building-modules` skill has the standard shape of each file, with examples, and `tests/test_standards.py` checks it. Every class the app runs must be listed in its tuple; nothing is discovered by scanning. When an operation does not fit the standard handler actions (`index`, `create`, `store`, `show`, `edit`, `update`, `destroy`), add a sub-resource module (`published_posts.store`) instead of a new verb.

## Production & Monitoring Essentials

- **Probes:** `Routes(health="/up", ready="/ready")` — `/ready` checks DB, Redis, and pending migrations, returning `503` during graceful shutdown.
- **Multi-worker server:** `WEB_CONCURRENCY=4 exec .venv/bin/uvicorn app.bootstrap:create_app --factory --no-proxy-headers --no-access-log --host 0.0.0.0 --port 8000 --timeout-graceful-shutdown 30` (requires shared `CACHE_DRIVER=redis|database` and `BROADCAST_DRIVER=redis|null`).
- **Reverse proxies:** `TRUSTED_PROXIES` defaults to empty `()` (fail-closed); set explicit proxy IPs/CIDRs behind a reverse proxy.
- **Telemetry & error reporting:** `karu.log` auto-scrubs `SECRET_KEYS` + `Options(log_secret_keys=...)`; compose error trackers with `Errors(report=...)`; enable Prometheus via `METRICS_ENABLED=true` + `METRICS_AUTH_TOKEN`; enable OpenTelemetry (`karu[otel]`) via `TRACING_ENABLED=true` + `TracingConfig(ignore_incoming_headers=True)` (spans scrub secrets with the same rules as logs).
- **Operational monitoring (`karu-contrib[admin]`):** `AdminPackage(can_operate=...)` monitors pending migrations, caches, queues waiting > 5 min (`waiting_since()`), failed jobs, late/failed scheduled tasks, and failed/abandoned workflows. Schedule `admin:check --mail=...`, `admin:prune-history --days=365`, `workflow:recover`, `workflow:prune`, and `ai:prune` (plus external cron/uptime monitoring for `admin:check` / `/ready`).
- **OpenAPI 3.1:** Enable via `OPENAPI_ENABLED=true` or `Options(openapi=OpenAPIConfig(...))`; give every JSON route its response model with `.openapi(response=...)`, or the document has no success body for it (a chat route needs nothing declared), and export with `openapi:export`.

## App & CLI Commands

**Standalone (`karu` CLI, no `App` required):**

- `help [command]`, `list`, `info`, `docs:search <query> [--limit=<n>]`
- `key:generate [--show] [--env-file=<path>] [--force]`
- `new <name> [--dir=<path>] [--force] [--api | --jinja] [--auth] [--db=sqlite|postgres] [--redis] [--no-git] [--karu-source=auto|pypi|<path>|git+<url>]`

**App commands (via `uv run python main.py <cmd>`):**

- Core, web & ops: `docs:search <query> [--limit=<n>]`, `route:list [--json] [-v]`, `openapi:export [-o <path>]`, `serve [--reload]`, `reverb:start [--host=<h>] [--port=<p>] [--path=<ws>] [--reload]`, `vendor:publish [--namespace=<ns>] [--force]`, `event:list`, `cache:clear [store]`, `cache:prune [store]`, `feature:purge [names...]`, `feature:override <name> <on|off>`, `feature:reset <name>`, `i18n:extract [locales...]`, `i18n:check [locales...]`, `search:import`, `search:flush`, `search:status`, `ai:prune --days=<n>`
- Database (`karu[sqlite]`/`karu[postgres]`): `migrate`, `migrate:status`, `migrate:check`, `migrate:fresh --force`, `schema:dump [--stdout] [--output=<path>]`, `db:seed [--force] [--seeder=<name>] [--mute-events]`
- Queues, workflows & scheduler: `queue:work [--reload]`, `queue:status`, `queue:failed`, `queue:show`, `queue:retry`, `queue:forget`, `queue:flush`, `queue:clear`, `workflow:list`, `workflow:inspect`, `workflow:cancel`, `workflow:retry`, `workflow:recover`, `workflow:prune`, `schedule:list`, `schedule:run`, `schedule:work [--reload]`
- Admin (`karu-contrib[admin]`): `admin:setup`, `admin:grant <email>`, `admin:revoke <email>`, `admin:members`, `admin:check [--mail=<addr>]`, `admin:prune-history --days=365`
- Page builder (`karu-contrib[pages]`): `pages:list`, `pages:create`, `pages:publish`, `pages:unpublish`, `pages:export`, `pages:import`, `pages:snapshots`, `pages:snapshot`, `pages:rollback`, `pages:schedule-run`
- Content (`karu-contrib[content]`): `content:sync`, `content:entries`, `content:publish`, `content:schedule-run`, `content:snapshots`, `content:snapshot`, `content:rollback`, `content:subscribers`, `content:send-issue <issue_id>`
- Teams (`karu-contrib[teams]`): `teams:grant <email> <role>`, `teams:revoke <email> <role>`, `teams:roles`, `teams:prune-invitations`
- Generators: `make:model <Name> [field:type ...] [-m] [-f]`, `make:migration <name> [field:type ...]`, `make:handler`, `make:test`, `make:event`, `make:listener <Name> --event=<Event>`, `make:command`, `make:seeder`, `make:job`, `make:notification`, `make:workflow`, `make:mail`, `make:agent`, `make:policy`, `make:package`

Use `--isolated` (or `--isolated=<code>`) for cache-locked single-instance runs, and `--force` for non-interactive production confirmations. See `cli-and-reference.md` for all flags and `.env` variables.
