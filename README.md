# Karu (கரு)

**Karu** *(Tamil: கரு — "core, kernel, essence")* is a full-stack, async-first Python web framework inspired by [Laravel for Go](https://github.com/laravel/go-framework).

Karu pairs a cohesive, zero-global-state application spine with best-in-class Python engines so you get a unified full-stack developer experience without reinventing battle-tested infrastructure.

## Core Principles

- **Zero global state** — Each HTTP request, queued job, console command, scheduled task, workflow step, and test client runs inside an isolated `ContextVar`-backed `AppScope` / `RequestScope` (with its own services, clock, memoized values, feature cache, and database transaction).
- **Explicit wiring** — `bootstrap/app.py` returns an `Options` object declaring routes, middleware, drivers, migrations, seeders, commands, schedule, listeners, jobs, workflows, packages, and services. Startup collects every configuration and registration error at once and fails fast.
- **Hybrid ecosystem stack** — Rather than rewriting low-level plumbing from scratch, Karu builds its unified developer experience over battle-tested engines:
  - **HTTP / ASGI / WebSockets:** Starlette low-level ASGI primitives + `uvicorn` / `granian` *(not FastAPI or Django)*
  - **SQL, pools & DDL:** SQLAlchemy Core + Alembic DDL / `batch_alter_table` *(not SQLAlchemy ORM)* with `psycopg`, `aiosqlite`, and `aiomysql`
  - **Validation:** Pydantic v2 (`pydantic-core`, Rust)
  - **Views, HTTP client, logs, crypto, storage, CLI:** Jinja2, `httpx`, `structlog`, `cryptography`, `argon2-cffi`, `obstore`, `click`, `rich`
- **Stateless `@dataclass` ORM & forward-only migrations** — Plain dataclass models with optional lightweight `model.Model` loaded-relation/connection tracking (no ActiveRecord base class or stateful session), an immutable query builder, fluent `schema.Blueprint` with SQLite table-rebuild emulation, and read/write replica routing with sticky writes.
- **Full-stack batteries included** — Inertia v3 + Vite + Head metadata, typed `Ability[U]` authorization policies, queues, durable replayable workflows, task scheduling, structured concurrency (`asyncio.TaskGroup`), local Reverb-compatible WebSocket server, feature flags, search, mail, notifications, SMS, Slack, and parallel isolated testing fakes.

## Workspace Commands

```bash
uv sync --dev
uv run karu --version
uv run ruff check .
uv run ruff format --check .
uv run ty check packages/karu/src tests
uv run pytest
```

## Documentation

See [`docs/implementation-plan.md`](docs/implementation-plan.md) for the architectural analysis of Laravel for Go (`v0.4.0` / `0.x`), the approved hybrid stack decisions, complete 60-package subsystem mapping, and phased implementation roadmap (Phases 0–8).

## Status

**Phase 0** workspace foundation complete (`packages/karu`, `starter/`, tooling, and CI). Ready to begin Phase 1.

## License

MIT — see [`LICENSE`](LICENSE).
