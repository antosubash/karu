# Karu Documentation (`v0.1.0`)

**Karu** is a full-stack, async-first Python web framework (`requires-python >= 3.12`) inspired by Laravel for Go. It pairs a zero-global-state ASGI 3.0 application spine with bounded, battle-tested Python ecosystem engines.

> These guides are bundled inside `karu.docs` and match the installed `karu` `v0.1.0` API surface. You can inspect them programmatically with `karu.docs.list_docs()` and `karu.docs.read_doc("documentation.md")`.

## Table of Contents

1. [Structure and Configuration](structure-and-config.md) — `App`, `Options`, `Routes`, `Package`/`Registrar`/`builder`, `config`, `log`, `crypt`, `date`, `str`, `number`, `numeric`, `once`, `background`, `on_finish`.
2. [HTTP and Routing](http-and-routing.md) — `web`, `routing.Router`, groups, named routes, `urls` & signed URLs, `cookie`, `middleware`, and realtime (`reverb`, `broadcast`).
3. [Database and Migrations](database-and-migrations.md) — `db` (`open_db`, query builder, transactions, sticky replicas, raw SQL), `schema` (`Schema`, `Blueprint`), and forward-only `migrate`.
4. [Models and Factories](models-and-factories.md) — `model` (`@model.dataclass`, `Model`, `ModelQuery`, soft deletes, 10 relationship types, eager loading, `morphs`), `pagination`, `factory`, `seed`, and `RefreshDatabase`.
5. [Validation and Security](validation-and-security.md) — `validation` (Pydantic v2, `Sometimes[T]`, `rule`, Precognition, `Unique`/`Exists`, file/image rules), `session`, `cache`, `redis`, `rate`, `hash`, and `auth` (including `auth.social`).
6. [Frontend and Inertia](frontend-and-inertia.md) — `view` (Jinja2 sync templates), `vite` (HMR + manifest + `karuHotFilePlugin`), `head` & JSON-LD, `inertia` v3, and `karu new`.
7. [Async and Operations](async-and-operations.md) — `event`, `task`, `Tick` / `TickRunner`, `lottery`, `inspiring`, `queue`, `schedule`, and `console`.
8. [Integrations and I/O](integrations-and-io.md) — `storage` (`LocalDisk`, `/storage` sandbox CSP, `S3Disk` via `obstore`), `httpclient`, `process`, and `mail`.
9. [Testing](testing.md) — `TestClient`, `call_asgi`, live-server pattern, `RefreshDatabase`, `TestResponse.assert_inertia()`, all 7 fakes, and `karu.testing.contracts`.

## Architecture Principles

- **Zero global mutable state:** Each HTTP request, queued job, console command, scheduled task, and test client runs inside an isolated `ContextVar`-backed `UnitScope` with separate transaction scope and copy-on-write log attributes. Karu never calls `structlog.configure()`, `trace.set_tracer_provider()`, or `load_dotenv()`.
- **Explicit wiring & fail-fast boot:** You declare routes, middleware, drivers, migrations, seeders, commands, schedule, listeners, jobs, ticks, packages, and services on `Options`. `App(options)` collects every configuration and registration problem into one `StartupError` instead of failing half-booted.
- **Strict ecosystem boundaries:**
  - **HTTP / ASGI:** Pure ASGI 3.0 `Kernel` (with lifespan), custom `Router`, `HandleCORS`, `TrustHosts`, and SSE. Starlette is limited strictly to stateless primitives (`Headers`, `MutableHeaders`, `URL`, `UploadFile`, `FormParser`, `MultiPartParser`, `FileResponse`, `WebSocket`) — never `BaseHTTPMiddleware` or `StaticFiles`.
  - **Database:** SQLAlchemy Core + local Alembic `Operations` / `batch_alter_table` — never SQLAlchemy ORM or global `alembic.op`.
  - **Templates & Validation:** Jinja2 with sync rendering (`enable_async=False`), Pydantic v2 (`pydantic-core`), per-`App` `structlog.wrap_logger()`, `cryptography`, and bounded-pool `argon2-cffi`.
- **No optional-extra imports at core import time:** Optional integrations (`sqlalchemy`, `redis`, `obstore`, `aiosmtplib`, `croniter`, `bcrypt`, `faker`) are imported lazily when used.

## Installation Extras

Base install (`pip install karu`) includes `starlette`, `uvicorn[standard]`, `pydantic`, `jinja2`, `httpx`, `cryptography`, `argon2-cffi`, `python-dotenv`, `python-multipart`, `structlog`, `click`, and `rich`.

| Extra | Packages | Enables |
| --- | --- | --- |
| `karu[sqlite]` | `sqlalchemy[asyncio]`, `alembic`, `aiosqlite` | SQLite async DB, schema, migrations, models |
| `karu[postgres]` | `sqlalchemy[asyncio]`, `alembic`, `psycopg[binary]` | PostgreSQL async DB, replicas, partial indexes |
| `karu[redis]` | `redis>=5.2` | `karu.redis` connections, cache/session stores, Redis queue |
| `karu[storage]` | `obstore>=0.5` | `S3Disk` (AWS S3, MinIO, R2, RustFS) |
| `karu[mail]` | `aiosmtplib>=3.0` | `SmtpTransport` |
| `karu[schedule]` | `croniter>=5.0` | Cron expressions in `karu.schedule` |
| `karu[bcrypt]` | `bcrypt>=4.2` | `bcrypt` driver in `karu.hash` |
| `karu[testing]` | `faker>=33.0` | Faker helpers in `karu.factory` |
| `karu[db]` | `sqlalchemy[asyncio]`, `alembic` | Driver-agnostic SQLAlchemy Core + Alembic |
| `karu[mysql]` | `sqlalchemy[asyncio]`, `alembic`, `aiomysql` | Future MySQL dialect package dependency |
| `karu[websockets]` | `websockets>=14.0` | WebSocket transport support |
| `karu[otel]` | `opentelemetry-api`, `opentelemetry-sdk`, `opentelemetry-exporter-otlp-proto-http` | OpenTelemetry exporter deps |

## Quickstart

```python
import karu
from karu import App, Options, Routes
from karu.routing import Router
from karu.web import Request, Response, json


def api_routes(r: Router) -> None:
    async def hello(req: Request) -> Response:
        return json({"message": "hello", "path": req.path})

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
uv sync                    # karu is installed from the checkout `karu new` ran from
pnpm install && pnpm run build
uv run python main.py migrate
uv run python main.py serve
uv run pytest
```

Generators: `make:model` (`-m`, `-f`), `make:migration`, `make:handler`, `make:test`, `make:listener`, `make:command`, `make:seeder`, `make:job` (see [Async and Operations](async-and-operations.md#generators-make)).

For quick CLI checks without an app instance:

```bash
karu --version
karu list
karu key:generate --show
karu info
```

## Scope: `v0.1.0` vs `v0.2.0+`

| Area | Included in `v0.1.0` | Deferred to `v0.2.0+` Packages |
| --- | --- | --- |
| Core & HTTP | `App`, `Options`, `Package`/`Registrar`, pure ASGI `Kernel`, `Router`, `middleware`, `urls`, `cookie`, `console`, `config`, `log`, `crypt`, utilities | — |
| Database & ORM | `db` (SQLite, PostgreSQL, sticky replicas), `schema`, forward-only `migrate`, `@model.dataclass`, 10 relations, `pagination`, `factory`, `seed` | `mysql` (`aiomysql`) dialect support |
| Auth & Security | `validation` + Precognition, `session`, `cache` (`flexible`, `memo`, locks), `redis`, `rate`, `hash`, `auth` (`SessionGuard`, `ViaGuard`, `Ability`, reset, verify, `auth.social`) | — |
| Frontend | `view` (Jinja2 sync), `vite`, `head` & JSON-LD, `inertia` v3 (+ SSR), ASGI WebSockets, `karu.reverb` hub (bounded outboxes, socket ids, channel protocol) + `karu.broadcast` (`local`/`redis`/`log`/`null`), `karu new` | `inertia.live()` |
| Async & Ops | `event`, `task`, `Tick`, `TickRunner`, `lottery`, `inspiring`, `queue` (`sync`, `memory`, `database`, `redis`, `discard`), `schedule` | `sqs` queue driver, durable `workflow` engine |
| Integrations | `storage` (`LocalDisk`, `MemoryDisk`, `S3Disk`), `httpclient`, `process`, `mail` (`log`, `discard`, `memory`, `smtp`, `resend`) | `notification`, `sms`, `slack`, external `search`, `feature` flags, full `tracing` |
| Testing | `TestClient`, `call_asgi`, `RefreshDatabase`, `TestResponse.assert_inertia()`, 6 fakes, `karu.testing.contracts` | — |
