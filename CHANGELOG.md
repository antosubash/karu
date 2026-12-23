# Changelog

All notable changes to **Karu** are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-23

First `v0.1.0` milestone release of **Karu** with OpenAPI 3.1, per-`App` observability, readiness probes, standalone Reverb server, full driver contract suites, and security hardening.

### Added

- **OpenAPI 3.1 (`karu.openapi`):** Automatic route/schema introspection from inline typed path params, Pydantic inputs, and `.openapi(...)` metadata; built-in `/openapi.json` plus optional Swagger UI / Scalar docs (`OpenAPIConfig`), and `openapi:export` CLI command.
- **Metrics & Tracing (`karu.metrics`, `karu.tracing`):** Per-`App` zero-global Prometheus `/metrics` (`MetricsConfig`, optional bearer auth, HTTP/DB pool/queue collectors), `RecordingTracer`, per-`App` `OTelTracer` (`OTelConfig` / `TRACING_*` env auto-wiring), automatic HTTP/DB/HTTP-client/queue spans, and W3C `traceparent` extraction/injection (`TRACING_IGNORE_INCOMING_HEADERS`).
- **Readiness Probes & Standalone Reverb:** Opt-in `Routes(ready="/ready")` readiness probe checking DB/Redis connectivity and returning `503` during graceful shutdown drain; standalone `reverb:start` console command; `MiddlewareStacks.reverb`.
- **Database & Middleware:** Migration concurrency locking in `Migrator.run()`, `PreventStaleDatabaseReads` cross-request sticky-read middleware, `DB.use_write_pdo()`, and public `karu.str.plural()` / `karu.str.singular()`.
- **Reusable Driver Contract Suites (`karu.testing.contracts`):** Added contract suites for `cache`, `session`, `queue`, `mail` (including live SMTP), `hash`, and `auth` `Users` providers alongside DB, schema, model, storage, rate, and broadcast contracts.

### Changed & Hardened

- **Fail-closed `TRUSTED_PROXIES` default:** `ServerConfig.trusted_proxies` now defaults to `()` instead of `("*",)` so untrusted `X-Forwarded-*` headers are never trusted by default.
- **Graceful worker & server shutdown:** Wired `SERVER_WORKERS` and `SERVER_SHUTDOWN_TIMEOUT` in `serve`, and bounded `Worker.run()` graceful shutdown waits.
- **Lean base packaging:** Base `import karu` stays free of optional extras (`sqlalchemy`, `alembic`, `redis`, `opentelemetry`, etc.); dropped unused `mysql` and `websockets` optional extras.
- **Config exports:** Exported `OTelConfig` from `karu` and `FilesystemsConfig`, `InertiaConfig`, `MailConfig`, `RedisConfig`, `ViewsConfig` from `karu.config`.

## [0.0.1] - 2026-12-21

Initial experimental release of **Karu** *(கரு)* — a full-stack, async-first Python 3.12+ web framework inspired by Laravel for Go.

> **Experimental:** APIs and internals may change without notice, and this release is not intended for production use.

### Added

- **Core Spine & Isolation:** `App`, `Options`, `Routes`, `Package`/`Registrar`/`builder`, fail-fast `StartupError` boot validation, `ContextVar`-backed `UnitScope` with zero global mutable state, `config`, per-`App` `structlog` logging, `crypt` (HKDF-SHA256 + AES-256-GCM), `date` (controllable `Clock`), `once`, `background`, `on_finish`, and `str`/`number`/`numeric` helpers.
- **HTTP, ASGI & Realtime:** Pure ASGI 3.0 `Kernel` with lifespan, custom `Router` (groups, named routes, parameter constraints), `urls` and signed URLs, encrypted `cookie` support, `middleware` (`HandleCORS`, `TrustHosts`, CSRF, sessions, rate limiting, security headers), SSE, ASGI WebSocket routing, in-process `karu.reverb.ChannelHub`, and `karu.broadcast` (`local`, `redis`, `log`, `null`).
- **Database, Schema & ORM:** SQLAlchemy Core engine (`sqlite` via `aiosqlite`, `postgres` via `psycopg`) with read/write replica routing and sticky writes, fluent `schema.Blueprint` + local Alembic `Operations` (including SQLite table-rebuild emulation), forward-only `migrate`, stateless `@model.dataclass` ORM with 10 relationship types, eager loading, soft deletes, `pagination`, `factory`, `seed`, and `RefreshDatabase`.
- **Validation, Auth & Security:** Pydantic v2 validation facade (`Sometimes[T]`, `rule`, Precognition, `Unique`/`Exists`, file/image rules), `session`, `cache` (single-flight SWR `flexible()`, bounded LRU `memo()`, locks), `redis`, `rate`, `hash` (bounded-pool Argon2id + optional bcrypt), and `auth` (`SessionGuard`, `ViaGuard`, `Ability`, password reset, email verification, `auth.social`).
- **Frontend & Scaffolding:** Sync Jinja2 `view`, `vite` (HMR + manifest + `karuHotFilePlugin`), `head` & JSON-LD, `inertia` v3 (including SSR), and `karu new` (`--api`, `--ssr`, Inertia/React/Vite/Tailwind, `--db`, `--redis`, `--karu-source`) plus `make:*` code generators.
- **Async & Operations:** `event` (sync + queued listeners), `task` (`asyncio.TaskGroup`, `Tick` / `TickRunner`), `queue` (`sync`, `memory`, `database`, `redis`, `discard`, unique jobs, chains/batches, failed jobs), `schedule` (`croniter`, overlap locks), `lottery`, `inspiring`, and `console` CLI.
- **Integrations & I/O:** `storage` (`LocalDisk`, `MemoryDisk`, `S3Disk` via `obstore`, `/storage` sandbox CSP + HTTP `Range`), `httpclient` (`httpx`), `process` (`pipe`/`pool`), and `mail` (`log`, `discard`, `memory`, `smtp`, `resend`).
- **Testing & Documentation:** `TestClient`, `call_asgi`, `RefreshDatabase`, `TestResponse.assert_inertia()`, test fakes (`MailFake`, `QueueFake`, `EventFake`, `StorageFake`, `HttpFake`, `ProcessFake`, `BroadcastFake`), reusable `karu.testing.contracts`, bundled version-matched `karu.docs` guides, and starter `.agents/skills/`.

[0.1.0]: https://github.com/antosubash/karu/releases/tag/v0.1.0
[0.0.1]: https://github.com/antosubash/karu/releases/tag/v0.0.1
