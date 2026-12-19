# Karu (கரு)

**Karu** *(Tamil: கரு — "core, kernel, essence")* is a full-stack, async-first Python web framework inspired by [Laravel for Go](https://github.com/laravel/go-framework).

Karu pairs a cohesive, zero-global-state application spine with best-in-class Python engines so you get a unified full-stack developer experience without reinventing battle-tested infrastructure.

## Core Principles

- **Zero global state & no hidden singletons** — Each HTTP request, queued job, console command, scheduled task, workflow step, and test client runs inside an isolated `ContextVar`-backed `UnitScope` with separate `_tx_scope` and copy-on-write log attributes. Karu never calls `structlog.configure()`, `trace.set_tracer_provider()`, or `load_dotenv()`.
- **Explicit wiring** — `bootstrap.py` returns an `Options` object declaring routes, middleware, drivers, migrations, seeders, commands, schedule, listeners, jobs, workflows, packages, and services. Startup collects every configuration and registration error at once into a single `StartupError` and fails fast.
- **Strict hybrid ecosystem boundary** — Rather than rewriting low-level plumbing from scratch or leaking framework globals, Karu builds its spine over carefully bounded engines:
  - **HTTP / ASGI / WebSockets:** Pure ASGI 3.0 `Kernel` (with full `lifespan`), custom `Router`, `HandleCORS`, `TrustHosts`, and SSE. Starlette is restricted strictly to stateless primitives (`Headers`, `MutableHeaders`, `URL`, `UploadFile`, `FormParser`, `MultiPartParser`, `FileResponse`, `WebSocket`) — never `BaseHTTPMiddleware` or `StaticFiles`. Served by `uvicorn[standard]` with `proxy_headers=False` (or `granian`).
  - **SQL, pools & DDL:** SQLAlchemy Core + local Alembic `Operations` / `batch_alter_table` *(never SQLAlchemy ORM or global `alembic.op`)* with `psycopg`, `aiosqlite`, and `aiomysql`.
  - **Validation & JSON:** Pydantic v2 (`pydantic-core`, Rust) with single-pass JSON transforms, `Sometimes[T]`, and `html_safe_json_dumps()`.
  - **Views, HTTP client, logs, crypto, storage, CLI:** Jinja2 (sync `enable_async=False`), `httpx`, per-`App` `structlog.wrap_logger()`, `cryptography` (HKDF-SHA256 + AES-256-GCM with AAD), bounded-pool `argon2-cffi`, `obstore`, `click`, `rich`.
- **Stateless `@dataclass` ORM & forward-only migrations** — Plain dataclass models with optional lightweight `model.Model` loaded-relation/connection state, immutable query builder, fluent `schema.Blueprint` with SQLite table-rebuild emulation, and read/write replica routing with sticky writes.
- **Tiered roadmap** — `v0.1.0` (~15–25k LOC) delivers the complete core full-stack framework (Phases 0–4 + core Phase 5a + core Phase 6); full 60-package parity (~45–75k LOC) continues in `v0.2.0+` via first-party `Package`s (`workflow`, embedded `reverb`, external `search`, `sms`, `slack`, `sqs`, `mysql`).

## Workspace Commands

```bash
uv sync --dev
uv run karu --version
uv run ruff check .
uv run ruff format --check .
uv run ty check packages/karu/src tests starter
uv run pytest
```

## Documentation

See [`docs/implementation-plan.md`](docs/implementation-plan.md) for the architectural analysis of Laravel for Go (`v0.4.0` / `0.x`), the approved hybrid stack and Starlette boundaries, Security Architecture Invariants, dialect capability matrix, 60-package subsystem mapping, and tiered implementation roadmap.

## Status

Phase 0 complete; **Phase 0.5 & Phase 1** (runtime contracts, core foundation, pure ASGI kernel, router, middleware, console CLI, 3-tier testing harness, and incremental `starter/`) in active development.

## License

MIT — see [`LICENSE`](LICENSE).
