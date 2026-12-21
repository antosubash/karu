# Karu (கரு)

> [!WARNING]
> **Experimental project:** Karu is an active experiment exploring a Laravel-for-Go-inspired full-stack web framework architecture in Python. APIs and internals may change without notice, and it is **not** intended for production use.

**Karu** *(Tamil: கரு — "core, kernel, essence")* is a full-stack, async-first Python web framework inspired by [Laravel for Go](https://github.com/laravel/go-framework).

Karu pairs a cohesive, zero-global-state application spine with best-in-class Python engines so you get a unified full-stack developer experience without reinventing battle-tested infrastructure.

## Core Principles

- **Zero global state & no hidden singletons** — Each HTTP request, queued job, console command, scheduled task, and test client runs inside an isolated `ContextVar`-backed `UnitScope` with separate `_tx_scope` and copy-on-write log attributes. Karu never calls `structlog.configure()`, `trace.set_tracer_provider()`, or `load_dotenv()`.
- **Explicit wiring** — `bootstrap.py` returns an `Options` object declaring routes, middleware, drivers, migrations, seeders, commands, schedule, listeners, jobs, ticks, packages, and services. Startup collects every configuration and registration error at once into a single `StartupError` and fails fast.
- **Strict hybrid ecosystem boundary** — Rather than rewriting low-level plumbing from scratch or leaking framework globals, Karu builds its spine over carefully bounded engines:
  - **HTTP / ASGI / WebSockets:** Pure ASGI 3.0 `Kernel` (with full `lifespan`), custom `Router`, `HandleCORS`, `TrustHosts`, and SSE. Starlette is restricted strictly to stateless primitives (`Headers`, `MutableHeaders`, `URL`, `UploadFile`, `FormParser`, `MultiPartParser`, `FileResponse`, `WebSocket`) — never `BaseHTTPMiddleware` or `StaticFiles`. Built-in `serve` uses `uvicorn[standard]` with `proxy_headers=False` (Granian can be used as an external ASGI deployment server).
  - **SQL, pools & DDL:** SQLAlchemy Core + local Alembic `Operations` / `batch_alter_table` *(never SQLAlchemy ORM or global `alembic.op`)* with `psycopg` and `aiosqlite` (`aiomysql` planned for `v0.2.0+`).
  - **Validation & JSON:** Pydantic v2 (`pydantic-core`, Rust) with single-pass JSON transforms, `Sometimes[T]`, and `html_safe_json_dumps()`.
  - **Views, HTTP client, logs, crypto, storage, CLI:** Jinja2 (sync `enable_async=False`), `httpx`, per-`App` `structlog.wrap_logger()`, `cryptography` (HKDF-SHA256 + AES-256-GCM with AAD), bounded-pool `argon2-cffi`, `obstore`, `click`, `rich`.
- **Stateless `@dataclass` ORM & forward-only migrations** — Plain dataclass models with optional lightweight `model.Model` loaded-relation/connection state, immutable query builder, fluent `schema.Blueprint` with SQLite table-rebuild emulation, and read/write replica routing with sticky writes.

## Quickstart

Scaffold a full-stack Karu + Inertia v3 + React + Vite + Tailwind app:

```bash
uvx karu new my-app              # or `uv run karu new my-app --dir=..` from a source checkout
cd my-app
uv sync
pnpm install && pnpm run build   # skip for --api / --ssr
uv run python main.py migrate
uv run python main.py serve
uv run pytest
```

When run from PyPI (`uvx karu new`), `karu new` installs `karu` from PyPI. When run from a local
checkout, it points `[tool.uv.sources]` at that checkout (override with `--karu-source=pypi`,
`--karu-source=<path>`, or `--karu-source=git+<url>[@<rev>]`). Pick extras with
`--db=sqlite|postgres` and `--redis`; `--api` / `--ssr` scaffold pure-Python apps.

Inspect the version-matched documentation bundled inside `karu.docs`:

```python
from karu.docs import docs_dir, list_docs, read_doc

print(docs_dir())
print(list_docs())
print(read_doc("documentation.md"))
```

Standalone CLI utilities (no app instance required):

```bash
uv run karu --version
uv run karu list
uv run karu info
uv run karu key:generate --show
```

## Workspace Commands

```bash
uv sync --frozen --dev
uv run karu --version
uv run ruff check .
uv run ruff format --check .
uv run ty check packages/karu/src tests starter
uv run pytest
```

## Documentation

- **Bundled guides:** `packages/karu/src/karu/docs/` (start at [`documentation.md`](packages/karu/src/karu/docs/documentation.md)), also accessible programmatically via `karu.docs`.
- **Starter agent skills:** `starter/.agents/skills/` (mirrored into `packages/karu/src/karu/_starter_template/.agents/skills/` and copied by `karu new`).
- **Changelog:** [`CHANGELOG.md`](CHANGELOG.md).
- **Architecture & roadmap:** [`docs/implementation-plan.md`](docs/implementation-plan.md) covers the Laravel for Go baseline, hybrid ecosystem boundaries, security invariants, dialect capability matrix, subsystem mapping, and tiered roadmap.

## Status

**Experimental — `v0.0.1` initial release** — Phases 0, 0.5, 1, 2a, 2b, 3, 4, 5a (`event`, `task`/`Tick`, `queue` `sync`/`memory`/`database`/`redis`/`discard`, `schedule`), 6 core (`storage` local/public/memory/S3 with HTTP `Range`, `httpclient`, `process` with `pipe`/`pool`, `mail` log/discard/memory/smtp/resend), ASGI WebSocket routing with in-process `karu.reverb.ChannelHub`, and 8 (bundled `karu.docs`, starter `.agents/skills/`, wheel packaging checks, and release metadata).

### Deferred to `v0.2.0+` Packages

- `mysql` (`aiomysql`) database dialect
- `sqs` queue driver and durable `workflow` engine (Phase 5b)
- Multi-node distributed `reverb` + `inertia.live()` (Phase 7; single-process `karu.reverb.ChannelHub` and ASGI WebSocket routing are included in `v0.1.0`)
- `notification`, `sms`, and `slack` integrations (Phase 6 extensions)
- `feature` flags, external `search` engines, and full OpenTelemetry `tracing` (Phase 7)

## License

MIT — see [`LICENSE`](LICENSE).
