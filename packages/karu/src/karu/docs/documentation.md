# Karu Documentation

**Karu** is a full-stack, async-first Python web framework (`requires-python >= 3.12`). It pairs a zero-global-state ASGI 3.0 application spine with bounded, battle-tested Python ecosystem engines.

> These guides are bundled inside `karu.docs` and match the installed `karu` API surface. You can inspect and search them programmatically with `karu.docs.list_docs()`, `karu.docs.read_doc("documentation.md")`, and `karu.docs.search_docs("workflow")`, or via `karu docs:search <query>`.

## Table of Contents

1. [Structure and Configuration](structure-and-config.md) — `App`, `Options`, `Routes` (`/up`, `/ready`), `Package`/`Registrar`/`builder`, `config`, `log`, `metrics`, `tracing`, `crypt`, `date`, `str`, `number`, `numeric`, `once`, `background`, `on_finish`.
2. [HTTP and Routing](http-and-routing.md) — `web`, `routing.Router`, `openapi`, groups, named routes, `urls` & signed URLs, `cookie`, `middleware`, and realtime (`reverb`, `reverb:start`, `broadcast`).
3. [Database and Migrations](database-and-migrations.md) — `db` (`open_db`, query builder, transactions, sticky replicas, raw SQL), `schema` (`Schema`, `Blueprint`), and forward-only `migrate`.
4. [Models and Factories](models-and-factories.md) — `orm` (SQLAlchemy models with timestamps, soft deletes, hidden and encrypted columns, events, relations), `pagination`, `factory`, `seed`, `RefreshDatabase`.
5. [Validation and Security](validation-and-security.md) — `validation` (Pydantic v2, `MISSING`, `rule`, Precognition, `Unique`/`Exists`, file/image rules), `session`, `cache`, `redis`, `rate`, `hash`, and `auth` (including `auth.social`).
6. [Build Login](authentication.md) — sign-up, login, logout, email verification and password reset, step by step.
7. [Frontend and Inertia](frontend-and-inertia.md) — `view` (Jinja2 sync templates), `vite` (HMR + manifest + `karuHotFilePlugin`), `head` & JSON-LD, `inertia` v3, and `karu new`.
8. [Async and Operations](async-and-operations.md) — `event`, `task`, `Tick` / `TickRunner`, `lottery`, `inspiring`, `queue`, `workflow` (durable replayable workflows, `workflow:*` CLI), `schedule`, and `console`.
9. [Integrations and I/O](integrations-and-io.md) — `storage` (`LocalDisk`, `/storage` sandbox CSP, `S3Disk` via `obstore`), `httpclient`, `process`, `mail`, `notification`, `feature` (scoped feature flags, `feature:purge`), and `search` (`Memory`/`Database`/`PgVector`, `search:*` CLI).
10. [Localization](localization.md) — `i18n` (gettext `.po` files, `SetLocale`, `use_locale`, `useI18n` for React, `i18n:extract`, `i18n:check`).
11. [AI Agents](ai.md) — `ai` (Pydantic AI agents with `ai.Karu()`, `ai.chat()` streaming, saved conversations, `ai:prune`).
12. [Testing](testing.md) — `TestClient`, `call_asgi`, live-server pattern, `RefreshDatabase`, `TestResponse.assert_inertia()`, all 12 fakes, and `karu.testing.contracts`.
13. [Upgrading](upgrading.md) — what to change in an app written for an earlier version.

## Architecture Principles

- **Zero global mutable state:** Each HTTP request, queued job, console command, scheduled task, and test client runs inside an isolated `ContextVar`-backed `UnitScope` with separate transaction scope and copy-on-write log attributes. Karu never calls `structlog.configure()`, `trace.set_tracer_provider()`, or `load_dotenv()`.
- **Explicit wiring & fail-fast boot:** You declare routes, middleware, drivers, migrations, seeders, commands, schedule, listeners, jobs, ticks, packages, and services on `Options`. `App(options)` collects every configuration and registration problem into one `StartupError` instead of failing half-booted.
- **Strict ecosystem boundaries:**
  - **HTTP / ASGI:** Pure ASGI 3.0 `Kernel` (with lifespan), custom `Router`, `HandleCORS`, `TrustHosts`, and SSE. Starlette is limited strictly to stateless primitives (`Headers`, `MutableHeaders`, `URL`, `UploadFile`, `FormParser`, `MultiPartParser`, `FileResponse`, `WebSocket`) — never `BaseHTTPMiddleware` or `StaticFiles`.
  - **Database:** SQLAlchemy Core + local Alembic `Operations` / `batch_alter_table` — never global `alembic.op`.
  - **Templates & Validation:** Jinja2 with sync rendering (`enable_async=False`), Pydantic v2 (`pydantic-core`), per-`App` `structlog.wrap_logger()`, `cryptography`, and bounded-pool `argon2-cffi`.
- **No optional-extra imports at core import time:** Optional integrations (`sqlalchemy`, `redis`, `obstore`, `aiosmtplib`, `croniter`, `bcrypt`, `faker`, `babel`, `pydantic-ai-slim`) are imported lazily when used.

## Installation Extras

Base install (`pip install karu`) includes `starlette`, `uvicorn[standard]`, `pydantic`, `jinja2`, `httpx2`, `cryptography`, `argon2-cffi`, `python-dotenv`, `python-multipart`, `structlog`, `click`, and `rich`.

| Extra | Packages | Enables |
| --- | --- | --- |
| `karu[sqlite]` | `sqlalchemy[asyncio]`, `alembic`, `aiosqlite` | SQLite async DB, schema, migrations, models |
| `karu[postgres]` | `sqlalchemy[asyncio]`, `alembic`, `psycopg[binary]` | PostgreSQL async DB, replicas, partial indexes |
| `karu[redis]` | `redis>=5.2` | `karu.redis` connections, cache/session stores, Redis queue |
| `karu[storage]` | `obstore>=0.5` | `S3Disk` (AWS S3, MinIO, R2, RustFS) |
| `karu[mail]` | `aiosmtplib>=3.0` | `SmtpTransport` |
| `karu[schedule]` | `croniter>=5.0` | Cron expressions in `karu.schedule` |
| `karu[bcrypt]` | `bcrypt>=4.2` | `bcrypt` driver in `karu.hash` |
| `karu[social]` | `authlib>=1.10`, `joserfc>=1.6.8` | `karu.auth.social` providers |
| `karu[i18n]` | `babel>=2.16` | Reading and writing the `.po` files of `karu.i18n` |
| `karu[testing]` | `faker>=33.0` | Faker helpers in `karu.factory` |
| `karu[db]` | `sqlalchemy[asyncio]`, `alembic` | Driver-agnostic SQLAlchemy Core + Alembic |
| `karu[ai]` | `pydantic-ai-slim>=2.84` | `karu.ai` agents and chat (add your provider, e.g. `pydantic-ai-slim[anthropic]`) |
| `karu[otel]` | `opentelemetry-api`, `opentelemetry-sdk`, `opentelemetry-exporter-otlp-proto-http` | Per-`App` OpenTelemetry `OTelTracer` and OTLP HTTP exporter |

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
karu new my-app            # --api / --ssr, --db=postgres, --redis, --karu-source=...
cd my-app
uv sync                    # installs karu from PyPI, or from the checkout `karu new` ran from
pnpm install && pnpm run build
uv run python main.py migrate
uv run python main.py serve
uv run pytest
```

`serve --reload` restarts the server when Python code, `.env` or translations change. `queue:work`, `schedule:work` and `reverb:start` take `--reload` too. It is for development. Templates and front-end files need no restart. On Windows a restart ends the process at once, so a running job is cut off and retried later.

Generators: `make:model` (`-m`, `-f`), `make:migration`, `make:handler`, `make:test`, `make:event`, `make:listener`, `make:command`, `make:seeder`, `make:job`, `make:notification`, `make:workflow`, `make:mail`, `make:policy`, `make:package` (see [Async and Operations](async-and-operations.md#generators-make)).

For quick CLI checks without an app instance:

```bash
karu --version
karu list
karu key:generate --show
karu info
karu docs:search workflow
```

## Scope

| Area | Included in Core | Deferred to Future Packages |
| --- | --- | --- |
| Core & HTTP | `App`, `Options`, `Package`/`Registrar`, pure ASGI `Kernel`, `Router`, `openapi`, `Routes` (`/up`, `/ready`), `middleware`, `urls`, `cookie`, `console`, `config`, `log`, `metrics`, `tracing`, `crypt`, utilities | — |
| Database & ORM | `db` (SQLite, PostgreSQL, sticky replicas), `schema`, forward-only `migrate` (with concurrency lock), `orm` (SQLAlchemy models with timestamps, soft deletes, hidden and encrypted columns, events), `pagination`, `factory`, `seed` | — |
| Auth & Security | `validation` + Precognition, `session`, `cache` (`flexible`, `memo`, locks), `redis`, `rate`, `hash`, `auth` (`SessionGuard`, `ViaGuard`, `Ability`, reset, verify, `auth.social`) | — |
| Frontend | `view` (Jinja2 sync), `vite`, `head` & JSON-LD, `inertia` v3 (+ SSR + `karu.inertia.live()`), ASGI WebSockets, `karu.reverb` hub (`reverb:start`, bounded outboxes, socket ids, channel protocol) + `karu.broadcast` (`local`/`redis`/`log`/`null`), `karu new` | — |
| Async & Ops | `event`, `task`, `Tick`, `TickRunner`, `lottery`, `inspiring`, `queue` (`sync`, `memory`, `database`, `redis`, `discard`), `workflow` (durable replayable workflows, `workflow:*` CLI), `schedule` | — |
| Integrations | `storage` (`LocalDisk`, `MemoryDisk`, `S3Disk`), `httpclient`, `process`, `mail` (`log`, `discard`, `memory`, `smtp`), `notification`, `feature` (scoped feature flags, `feature:purge`), `search` (`Null`, `Memory`, `Database`, `PgVector`, `search:*`), `ai` (Pydantic AI agents, chat, saved conversations) | — |
| Testing | `TestClient`, `call_asgi`, `RefreshDatabase`, `TestResponse.assert_inertia()`, 12 fakes (including `AIFake`, `FeatureFake`, `NotificationFake`, `SearchFake`, `WorkflowFake`), `RecordingTracer`, `karu.testing.contracts` | — |
