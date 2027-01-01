# Karu Documentation

**Karu** is a full-stack, async-first Python web framework (`requires-python >= 3.12`). It pairs a zero-global-state ASGI 3.0 application spine with bounded, battle-tested Python ecosystem engines.

> These guides are bundled inside `karu.docs` and match the installed `karu` API surface. Search them from the terminal with `karu docs:search <query>`, or inspect them from Python with `karu.docs.list_docs()`, `karu.docs.read_doc("documentation.md")`, and `karu.docs.search_docs("workflow")`. The search and `read_doc` also take the guide of the installed [`karu-contrib`](#installation-extras) package (`karu-contrib.md`).

## Find What You Need

| If you want to… | Start here |
| --- | --- |
| Scaffold a new app, learn the mental model, or build your first resource | [Getting Started](getting-started.md) |
| Wire `Options`, `Services`, modular `Package`s, `Env`, encryption, or utilities | [Structure and Configuration](structure-and-config.md) |
| Define routes, handlers, SSE, middleware, signed URLs, or OpenAPI 3.1 | [HTTP and Routing](http-and-routing.md) |
| Build WebSockets, Reverb channels, presence, or realtime broadcasts | [Realtime, WebSockets & Broadcasting](realtime.md) |
| Query SQLite/PostgreSQL, manage transactions, prevent race conditions, or write migrations | [Database and Migrations](database-and-migrations.md) |
| Define SQLAlchemy ORM models, relations, pagination, factories, or seeders | [Models and Factories](models-and-factories.md) |
| Validate requests, handle uploads, configure sessions/CSRF/cache/rate limits, or write auth policies | [Validation and Security](validation-and-security.md) |
| Start with sign-up, login, email verification, and password reset (`karu new --auth`), or add them | [Build Login](authentication.md) |
| Build Inertia v3 + React + Vite pages, live props, React SSR, or Jinja2 templates | [Frontend and Inertia](frontend-and-inertia.md) |
| Set the brand, colors and dark mode, and keep pages easy to read and use | [Brand and Theme](theming.md) |
| Replace the look of Karu with your own, step by step | [Make Your Own Theme](custom-theme.md) |
| Make the app installable, with an offline page, icons and a service worker | [Installable Apps](pwa.md) |
| Translate an app with gettext `.po` files, `SetLocale`, and React `useI18n` | [Localization](localization.md) |
| Run events, tasks/ticks, background queues, scheduled jobs, or console commands | [Async and Operations](async-and-operations.md) |
| Build multi-step durable replayable workflows with retries, signals, and resume links | [Durable Workflows](workflows.md) |
| Store files (Local/S3), call HTTP APIs, sign webhooks, run subprocesses, send mail/notifications, or add feature flags and search | [Integrations and I/O](integrations-and-io.md) |
| Add Pydantic AI agents, streamed chat (`useChat`), and saved conversations | [AI Agents](ai.md) |
| Deploy multi-worker Uvicorn or multi-node clusters (`APP_CLUSTER=true`), configure probes, logging, Prometheus metrics, or OpenTelemetry tracing | [Deployment and Observability](deployment-and-observability.md) |
| Look up every CLI command, `make:*` generator or `.env` variable, or add an admin panel, page builder, articles and newsletter, or teams | [CLI, Generators, Environment & Admin Reference](cli-and-reference.md) |
| Test HTTP/Inertia/WebSockets, isolate DB tests, use all 13 fakes, or run driver contract suites | [Testing](testing.md) |

## Table of Contents

### Foundations
1. [Getting Started](getting-started.md) — installation, `karu new`, mental model (`Options`, `App`, `UnitScope`), standard layout, and first feature walkthrough.
2. [Structure and Configuration](structure-and-config.md) — `App`, `Options`, `Routes` (`/up`, `/ready`), `Package`/`Registrar`/`builder`, `config`, `log`, `metrics`, `tracing`, `crypt`, `dates`, `strings`, `number`, `numeric`, `once`, `background`, `on_finish`.

### Web & Realtime
3. [HTTP and Routing](http-and-routing.md) — `web`, `routing.Router`, `openapi`, groups, named routes, `urls` & signed URLs, `cookie`, `middleware`, `X-Karu-Reason`, and shareable cacheable pages.
4. [Realtime, WebSockets & Broadcasting](realtime.md) — `reverb` (`ChannelHub`, `serve`, `reverb:start`), `broadcast` (`Channel`/`PrivateChannel`/`PresenceChannel`, `local`/`redis`/`log`/`null`), presence across nodes, message history/resume, and access revocation.

### Data
5. [Database and Migrations](database-and-migrations.md) — `db` (`open_db`, query builder, transactions, `db.session()`, sticky replicas, concurrency safety, raw SQL), `schema` (`Schema`, `Blueprint`), and forward-only `migrate`.
6. [Models and Factories](models-and-factories.md) — `orm` (SQLAlchemy models with timestamps, soft deletes, hidden and encrypted columns, events, relations), `pagination`, `factory`, `seed`, `RefreshDatabase`.

### Security & Authentication
7. [Validation and Security](validation-and-security.md) — `validation` (Pydantic v2, `MISSING`, rules, Precognition, `Unique`/`Exists`, file/image rules), `session`, `cache`, `redis`, `rate`, `hash`, and `auth` (including `auth.social`).
8. [Build Login](authentication.md) — `karu new --auth`: sign-up, login, logout, email verification, and password reset, and how to add them to an existing app.

### Frontend & Localization
9. [Frontend and Inertia](frontend-and-inertia.md) — `view` (Jinja2 sync templates), `vite` (HMR + manifest + `karuHotFilePlugin`), `head` & JSON-LD, `inertia` v3 (+ live props & React SSR), and `karu new`.
10. [Brand and Theme](theming.md) — `brand` (`Brand`, `ThemeTokens`, `ColorPair`, `contrast_problems`), do's and don'ts, and example brands.
11. [Make Your Own Theme](custom-theme.md) — tokens, the panel and its drawing, and layout: how to replace the default look.
12. [Installable Apps](pwa.md) — `pwa` (`PWA`, `AppIcon`, `Shortcut`, `pwa_head()`), what a device keeps, and the offline page.
13. [Localization](localization.md) — `i18n` (gettext `.po` files, `SetLocale`, `use_locale`, `useI18n` for React, `i18n:extract`, `i18n:check`).

### Background Work, Integrations & AI
14. [Async and Operations](async-and-operations.md) — `event`, `task`, `Tick` / `TickRunner`, `lottery`, `inspiring`, `queue`, `schedule`, and `console`.
15. [Durable Workflows](workflows.md) — `workflow` (`Workflow`, `WorkflowContext`, steps, retries, `parallel`, typed `Inbox`, `claim_token`, `resume_url`, child workflows, `workflow:*` CLI).
16. [Integrations and I/O](integrations-and-io.md) — `storage` (`LocalDisk`, `/storage` sandbox CSP, `S3Disk` via `obstore`), `httpclient` (`public_only()`, signed webhooks), `process`, `mail`, `notification`, `feature` (scoped feature flags, rollouts, overrides), and `search` (`Memory`/`Database`/`PgVector`).
17. [AI Agents](ai.md) — `ai` (Pydantic AI agents with `ai.Karu()`, `ai.chat()` streaming, saved conversations, `ai:prune`).

### Operations, Reference & Testing
18. [Deployment and Observability](deployment-and-observability.md) — multi-worker Uvicorn, multi-node deployments (`APP_CLUSTER=true`), process signals, production security checklist, `/up` & `/ready`, structured logging (`karu.log`), Prometheus metrics (`karu.metrics`), and OpenTelemetry tracing (`karu.tracing`).
19. [CLI, Generators, Environment & Contrib Reference](cli-and-reference.md) — every standalone/app CLI command, all 15 `make:*` generators, full `.env` variable tables, and the `karu-contrib` modules (`admin`, `pages`, `content`, `teams`).
20. [Testing](testing.md) — `TestClient`, `call_asgi`, `live_server`, `RefreshDatabase`, `assert_query_count`, `TestResponse.assert_inertia()`, all 13 fakes, and `karu.testing.contracts`.

## Architecture Principles

- **Zero global mutable state:** Each HTTP request, queued job, console command, scheduled task, and test client runs inside an isolated `ContextVar`-backed `UnitScope` with separate transaction scope and copy-on-write log attributes. Karu never calls `structlog.configure()`, `trace.set_tracer_provider()`, or `load_dotenv()`.
- **Explicit wiring & fail-fast boot:** You declare routes, middleware, drivers, migrations, seeders, commands, schedule, listeners, jobs, ticks, packages, and services on `Options`. `App(options)` collects every configuration and registration problem into one `StartupError` instead of failing half-booted.
- **Strict ecosystem boundaries:**
  - **HTTP / ASGI:** Pure ASGI 3.0 `Kernel` (with lifespan and `asgi_middleware`), custom `Router`, `HandleCORS`, `TrustHosts`, and SSE. Uses Starlette's primitives (`Headers`, `MutableHeaders`, `URL`, `UploadFile`, `FormParser`, `MultiPartParser`, `FileResponse`, `WebSocket`) and supports pure-ASGI Starlette middleware (`GZipMiddleware`, `HTTPSRedirectMiddleware`, etc.) directly — never `BaseHTTPMiddleware`.
  - **Database:** SQLAlchemy Core + local Alembic `Operations` / `batch_alter_table` — never global `alembic.op`.
  - **Templates & Validation:** Jinja2 with sync rendering (`enable_async=False`), Pydantic v2 (`pydantic-core`), per-`App` `structlog.wrap_logger()`, `cryptography`, and bounded-pool `argon2-cffi`.
- **No optional-extra imports at core import time:** Optional integrations (`sqlalchemy`, `redis`, `obstore`, `aiosmtplib`, `croniter`, `bcrypt`, `authlib`, `faker`, `babel`, `pydantic-ai-slim`, `opentelemetry`, `standardwebhooks`) are imported lazily when used.

## Installation Extras

Base install (`pip install karu`) includes `starlette`, `uvicorn[standard]`, `watchfiles`, `pydantic`, `jinja2`, `markupsafe`, `httpx2`, `httpcore2`, `cryptography`, `argon2-cffi`, `python-dotenv`, `python-multipart`, `structlog`, `click`, and `rich`.

| Extra | Packages | Enables |
| --- | --- | --- |
| `karu[sqlite]` | `sqlalchemy[asyncio]`, `alembic`, `aiosqlite` | SQLite async DB, schema, migrations, models |
| `karu[postgres]` | `sqlalchemy[asyncio]`, `alembic`, `psycopg[binary]` | PostgreSQL async DB, replicas, partial indexes |
| `karu[db]` | `sqlalchemy[asyncio]`, `alembic` | Driver-agnostic SQLAlchemy Core + Alembic |
| `karu[redis]` | `redis>=5.3` | `karu.redis` connections, cache/session stores, Redis queue, Redis broadcast |
| `karu[storage]` | `obstore>=0.5` | `S3Disk` (AWS S3, MinIO, R2, RustFS) |
| `karu[mail]` | `aiosmtplib>=5.1.2` | `SmtpTransport` |
| `karu[webhooks]` | `standardwebhooks>=1.4.2,<2` | Signing and verifying Standard Webhooks |
| `karu[schedule]` | `croniter>=5.0` | Cron expressions in `karu.schedule` |
| `karu[bcrypt]` | `bcrypt>=4.2` | `bcrypt` driver in `karu.hash` |
| `karu[push]` | `http-ece>=1.2,<2`, `joserfc>=1.6.8,<2` | The `push` notification channel |
| `karu[social]` | `authlib>=1.10,<2`, `joserfc>=1.6.8,<2` | `karu.auth.social` OAuth2/OIDC providers |
| `karu[i18n]` | `babel>=2.16` | Reading/writing `.po` catalogs and locale formatting in `karu.i18n` |
| `karu[testing]` | `faker>=33.0` | Faker helpers in `karu.factory` |
| `karu[ai]` | `pydantic-ai-slim>=2.84,<3` | `karu.ai` agents and chat (add your provider, e.g. `pydantic-ai-slim[anthropic]`) |
| `karu[otel]` | `opentelemetry-api`, `opentelemetry-sdk`, `opentelemetry-exporter-otlp-proto-http` | Per-`App` OpenTelemetry `OTelTracer` and OTLP HTTP exporter |

Official contrib modules live in the companion package [`karu-contrib`](https://github.com/antosubash/karu-contrib) (`karu_contrib.*`):

- `karu-contrib[admin]` adds a server-rendered `/admin` panel for models, operational monitoring ("needs attention", `admin:check`), failed jobs, schedules, workflows, cache, feature flags, and audit history (see [CLI and Reference](cli-and-reference.md#admin-panel-karu-contribadmin)).
- `karu-contrib[pages]` adds a drag-and-drop visual page builder and CMS at `/builder` with automatic snapshots and environment sync (see [CLI and Reference](cli-and-reference.md#page-builder-karu-contribpages)).
- `karu-contrib[content]` adds collections such as articles and news, written in Markdown or in the page builder, with translations, feeds and a newsletter, at `/content-studio`. It includes `pages` (see [CLI and Reference](cli-and-reference.md#content-and-newsletter-karu-contribcontent)).
- `karu-contrib[teams]` adds roles, teams whose records stay apart, invitations by mail and pages for members at `/teams` (see [Teams](validation-and-security.md#teams-karu-contribteams)).
- `karu-contrib[monitor]` adds an in-app activity inspector and health monitor at `/monitor` (see [Deployment and Observability](deployment-and-observability.md)).
- `karu-contrib[ml]` adds a zero-ML-dependency model serving spine (`ModelRegistry`, `InferencePool`, `MicroBatcher`, safe artifact staging).

## Quickstart

```python
import karu
from karu import App, Options, Routes
from karu.routing import Router
from karu.web import Request, Response, json_response


def api_routes(r: Router) -> None:
    async def hello(req: Request) -> Response:
        return json_response({"message": "hello", "path": req.path})

    r.get("/hello", hello).name("hello")


options = Options(
    routes=Routes(api=api_routes, api_prefix="/api", health="/up"),
)
app = App(options)

if __name__ == "__main__":
    karu.run(options)
```

To scaffold a full-stack Inertia + React + Vite + Tailwind app:

```bash
karu new my-app            # --api / --jinja, --db=postgres, --redis, --karu-source=...
cd my-app
uv sync                    # installs karu from PyPI, or from the checkout `karu new` ran from
pnpm install && pnpm run build
uv run python main.py migrate
uv run python main.py serve
uv run pytest
```

`serve --reload` restarts the server when Python code, `.env` or translations change. `queue:work`, `schedule:work` and `reverb:start` take `--reload` too. It is for development. Templates and front-end files need no restart. On Windows a restart ends the process at once, so a running job is cut off and retried later.

Generators: `make:model` (`-m`, `-f`), `make:migration`, `make:handler`, `make:test`, `make:event`, `make:listener`, `make:command`, `make:seeder`, `make:job`, `make:notification`, `make:workflow`, `make:mail`, `make:agent`, `make:policy`, `make:package` (see [CLI and Reference](cli-and-reference.md#code-generators-make)).

For quick CLI checks without an app instance:

```bash
karu --version
karu list
karu key:generate --show
karu info
karu docs:search workflow
```

## Scope

| Area | Included in Core | Optional Extra / `karu-contrib` |
| --- | --- | --- |
| Core & HTTP | `App`, `Options`, `Package`/`Registrar`, pure ASGI `Kernel`, `Router`, `openapi`, `Routes` (`/up`, `/ready`), `middleware`, `urls`, `cookie`, `console`, `config`, `settings`, `log`, `metrics`, `tracing`, `verify`, `crypt`, utilities | `karu[otel]`, `karu-contrib[admin]`, `karu-contrib[monitor]` |
| Database & ORM | `db` (SQLite, PostgreSQL, sticky replicas), `schema`, forward-only `migrate` (with concurrency lock), `orm` (SQLAlchemy models with timestamps, soft deletes, hidden and encrypted columns, events), `audit`, `pagination`, `factory`, `seed` | `karu[sqlite]`, `karu[postgres]`, `karu[db]` |
| Auth & Security | `validation` + Precognition, `session`, `cache` (`flexible`, `memo`, locks), `redis`, `rate`, `hash`, `auth` (`SessionGuard`, `ViaGuard`, `Ability`, reset, verify, `auth.social`) | `karu[redis]`, `karu[bcrypt]`, `karu[social]`, `karu-contrib[teams]` |
| Frontend & i18n | `view` (Jinja2 sync), `vite`, `head` & JSON-LD, `brand`, `pwa`, `inertia` v3 (+ SSR + `karu.inertia.live()`), `i18n`, ASGI WebSockets, `karu.reverb` hub (`reverb:start`) + `karu.broadcast` (`local`/`redis`/`log`/`null`), `karu new` | `karu[i18n]`, `karu-contrib[pages]`, `karu-contrib[content]` |
| Async & Ops | `event`, `task`, `Tick`, `TickRunner`, `lottery`, `inspiring`, `queue` (`sync`, `memory`, `database`, `redis`, `discard`), `workflow` (durable replayable workflows, `workflow:*` CLI), `schedule` | `karu[schedule]`, `karu[redis]` |
| Integrations & AI | `storage` (`LocalDisk`, `MemoryDisk`, `S3Disk`), `httpclient`, `process`, `mail` (`log`, `discard`, `memory`, `smtp`), `notification`, `feature` (scoped feature flags, rollouts, overrides), `search` (`Null`, `Memory`, `Database`, `PgVector`, `search:*`), `ai` (Pydantic AI agents, chat, saved conversations) | `karu[storage]`, `karu[mail]`, `karu[webhooks]`, `karu[push]`, `karu[ai]`, `karu-contrib[ml]` |
| Testing | `TestClient`, `call_asgi`, `live_server`, `RefreshDatabase`, `two_apps`, `TestResponse.assert_inertia()`, 13 fakes (`AIFake`, `BroadcastFake`, `EventFake`, `FeatureFake`, `HttpFake`, `MailFake`, `NotificationFake`, `ProcessFake`, `PushFake`, `QueueFake`, `SearchFake`, `StorageFake`, `WorkflowFake`), `RecordingTracer`, `karu.testing.contracts` | `karu[testing]` |
