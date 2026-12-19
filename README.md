# Laravel Py

**Laravel Py** is a full-stack Python web framework inspired by [Laravel for Go](https://github.com/laravel/go-framework) (`laravel/go` and `laravel/go-framework`).

It aims to bring the same productive, explicit, batteries-included architecture to modern async Python without global state or heavy indirection.

## Core Principles

- **Zero global state** — Each HTTP request, queued job, console command, scheduled task, and test client runs inside an isolated, context-scoped `AppScope` / `RequestScope` (with its own services, clock, memoized values, feature cache, and database transaction).
- **Explicit wiring** — `bootstrap/app.py` returns an `Options` object declaring routes, middleware, drivers, migrations, seeders, commands, schedule, listeners, jobs, workflows, packages, and services. Startup collects every configuration and registration error at once and fails fast.
- **Async-first ASGI 3.0 kernel** — Built directly on the ASGI 3.0 protocol (served via `uvicorn` or `granian`) rather than wrapping FastAPI or Django, giving full ownership of middleware ordering, error rendering, streaming/SSE, WebSockets/Reverb, and structured concurrency (`asyncio.TaskGroup`).
- **Stateless `@dataclass` ORM & dialect-aware query/schema builder** — Plain dataclass models, an immutable query builder, fluent `schema.Blueprint` with SQLite table-rebuild emulation, forward-only transactional migrations, and read/write replica routing with sticky writes.
- **Typed validation** — `@dataclass` forms with a `Sometimes[T]` sentinel (distinguishing omitted fields from explicit `None`), sync and async rules (including database `Unique`/`Exists`), and automatic 422 JSON vs redirect-back error handling.
- **Full-stack frontend integration** — Built-in Jinja2 views, Vite asset bundling, head/SEO metadata, and full Inertia v3 protocol support (React + TypeScript + Tailwind starter).
- **Batteries included** — Queues, durable replayable workflows, task scheduling, structured concurrency tasks, event broadcasting with a local Reverb-compatible WebSocket server, feature flags, search, mail, notifications, SMS, Slack, storage, HTTP client, and process runner.
- **First-class testing** — Isolated parallel `TestClient` with `RefreshDatabase`, time travel, fluent HTTP/JSON/Inertia/View/DB assertions, and dedicated subsystem fakes.

## Documentation

See [`docs/implementation-plan.md`](docs/implementation-plan.md) for the complete architectural analysis of Laravel for Go, Python design decisions and trade-offs, full 60-package subsystem mapping, and phased implementation roadmap (Phases 0–8).

## Status

Repository initialized with the architectural and implementation plan. No framework code has been written yet.

## License

MIT
