# Changelog

All notable changes to **Karu** are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.2.0] - 2026-12-23

Feature-complete `v0.2.0` release of **Karu** adding scoped feature flags, multi-channel notifications, SMS/Slack/AWS SES integrations, full-text and vector search, realtime live Inertia props, AWS SQS queues, durable replayable workflows with v2 primitives, OpenAPI AST introspection, expanded CLI generators & `docs:search`, full `.env`/`Config` wiring, Playwright browser E2E, and CI/release hardening.

### Added

- **Scoped Feature Flags (`karu.feature`):** Per-`App` `FeatureManager` with `UnitScope`-isolated memoization, `MemoryFeatureStore`, `DatabaseFeatureStore` (`features_migration()`), `RequireFeature` route middleware, `feature:purge` CLI command, `FeatureFake`, and `contract_feature_store`.
- **Notifications, SMS, Slack & AWS SES (`karu.notification`, `karu.sms`, `karu.slack`, `karu.mail.ses`):** Multi-channel `NotificationManager` (`mail`, `database` with `notifications_migration()`, `broadcast`, `sms`, `slack`, `ShouldQueue`), `SmsManager` (`Log`/`Memory`/`Twilio`/`Vonage`/`Telnyx` via `TelnyxSmsDriver` & `SMS_DRIVER=telnyx`, E.164 `karu.sms.normalize()`, fluent `SmsManager.to()`/`.use()`), `SlackManager` (`Log`/`Memory`/`Webhook`/`Api`, Block Kit helpers, `VerifySlackSignature` middleware, OAuth `authorize_url()`/`install()`, and interactive actions via `SlackInteraction`, `SlackAction`, `SlackInteractionRouter`), `SESTransport` (AWS SES v2 SigV4 over `karu.httpclient`), plus `NotificationFake`, `SmsFake`, `SlackFake`, and driver contract suites.
- **Full-Text & Vector Search (`karu.search`, `karu.db`):** `SearchManager` with 7 engines (`Null`, `Memory`, `Database` with `search_documents_migration()`, `PgVector` with `pgvector_documents_migration()`, `Meilisearch`, `Typesense`, `Turbopuffer`), model lifecycle auto-sync, `without_syncing_to_search()`, `search:import` / `search:flush` / `search:status` CLI commands, `SearchFake`, `contract_search_engine`, and `Query.where_full_text()` / `Query.order_by_vector_distance()`.
- **Realtime Live Inertia Props (`karu.inertia`):** `karu.inertia.live()` (`LiveProp`) and `broadcast_live()` over Reverb, starter `useLiveProps.ts` React hook (defaulting to `/ws` to match `reverb:start`), and `AssertableInertia.has_live()`.
- **AWS SQS Queue Driver & Durable Workflows (`karu.queue.sqs`, `karu.workflow`):** `SQSDriver` (AWS SQS JSON 1.0 + SigV4 over `karu.httpclient`, `QUEUE_DRIVER=sqs`) and deterministic replayable `karu.workflow` (`Workflow`, `WorkflowContext`, `WorkflowManager`, `MemoryWorkflowStore` / `DatabaseWorkflowStore` with `workflows_migration()`, persistent per-run `WorkflowRun.queue`, `workflow.run` / `workflow.step` tracing spans, `workflow:list` / `workflow:inspect` / `workflow:cancel` / `workflow:retry` CLI, `WorkflowFake`, `contract_workflow_store`).
- **Workflow v2 Primitives (`karu.workflow`):** Per-step `tries`/`backoff`/`timeout` and `ctx.fatal()` (`FatalStepError`), deterministic `ctx.parallel()`, typed `Inbox[T]` (`receive()`/`drain()`), HMAC-signed `ctx.claim_token()` / `verify_claim_token()` / `resume_with_token()`, and `RunSummary` / `RunFilter` / `WorkflowManager.runs()`.
- **OpenAPI AST Introspection & CLI Generators (`karu.openapi`, `karu.scaffold`, `karu.docs`):** Automatic OpenAPI introspection for in-body `r.validate()` / `r.validate_query()` calls and route/stack middleware (`Authenticate`, `Throttle`, `HandlePrecognition`); `make:notification`, `make:workflow`, `make:mail`, and `make:policy` generators; and standalone/app `docs:search` (`karu.docs.search_docs()`).
- **Config Wiring, Middleware & Helpers:** Full `.env`/`Config` wiring (`FeaturesConfig`, `SMSConfig` including `TELNYX_API_KEY`/`TELNYX_MESSAGING_PROFILE_ID`, `SlackConfig`, `SearchConfig`, `WorkflowConfig`, `MetricsEnvConfig` with `METRICS_*` & `SecretStr` auth token, `OpenAPIEnvConfig` with `OPENAPI_*`, `SQS_*`, `AWS_SES_*`, `SQS_ALLOW_HTTP`, `AWS_SES_ALLOW_HTTP`, `SEARCH_ALLOW_HTTP`, `S3_FORCE_PATH_STYLE`, `LOG_FORMAT`, `LOG_ACCESS_LEVEL`, `TRACING_SAMPLE_RATIO`, `TRACING_HEADERS`, `TRACING_IGNORE_INCOMING_HEADERS`) and `Callable[[App], ...]` store/engine factories on `Options`; `PreventStaleDatabaseReads`, `MiddlewareStacks.reverb`, and `karu.str.plural()` / `karu.str.singular()`.
- **Contract Coverage & Playwright Browser E2E:** Expanded driver contract suites (`FailoverStore`, `ResendTransport`, `SESTransport`, `PgVectorSearchEngine`, `MeilisearchEngine`, `TypesenseEngine`), Playwright browser E2E suite (`tests/e2e/`) with a CI `e2e` job, and expanded utility module unit tests.

### Changed & Hardened

- **Workflows survive dead workers:** A worker now leases the run it is working on (`lease_token` / `leased_until` on `workflow_runs`), so a run whose worker died continues when the queue redelivers its job, and `workflow:retry` accepts any run that hasn't completed and that no live worker holds. A worker that dies can no longer lose a signal it was reading or start a child workflow twice. Using a step name or an explicit `key=` twice in one run fails the run instead of silently replaying the first result. `WORKFLOW_STORE` defaults to `database` (add `workflows_migration()`), and to `memory` in tests.
- **Search index no longer receives hidden or encrypted columns:** `search:import` indexed raw database rows, so `model.hidden()` columns such as password hashes reached the search engine. It now hydrates models (skipping soft-deleted rows, and using the model's own table) and indexes `to_searchable_array()`. Automatic sync, `search.index()` and `search:import` all drop a model's own `hidden()` and `encrypted()` fields from its document. If you indexed models with a pre-release build, run `search:flush` and then `search:import`.
- **Runtime fixes & modularity:** `useLiveProps.ts` defaults to `/ws` matching `reverb:start`, `VerifySlackSignature` falls back to `SLACK_SIGNING_SECRET`, `TurbopufferEngine` validates filter keys and supports pagination, `App.close()` cleans up all cache stores, and `karu.search` engines were split into focused modules with SQL pagination pushdown.
- **App layout:** `karu new` and the starter app now use `app/routes/{web,api,channels}.py`, `app/database/{migrations,seeders,factories}/`, `app/commands/`, `app/jobs/`, `app/events/`, `app/listeners/`, `app/services.py` and `tests/feature/`, and the full-stack template ships `AGENTS.md`. The `make:*` commands write to these folders, and `make:command`, `make:job` and `make:seeder` now register what they create. They refuse names that would stop the app from starting (Python keywords, or a command or seeder name already in use). Existing apps that keep `app/migrations/` directly under `app/` keep generating there.
- **Leaner optional extras:** Dropped unused `mysql` and `websockets` optional extras (PostgreSQL and SQLite only).
- **CI & release hardening:** Added `otel` to dev extras, switched CI Postgres service to `pgvector/pgvector:pg17`, added `--cov=karu` coverage reporting in CI, expanded live Postgres/pgvector test coverage and optional-extra isolation tests, and expanded `release.yml` with bare-wheel smoke checks, `_starter_template` frontend checks, and a `pytest` verification gate.

## [0.1.0] - 2026-12-23

First `v0.1.0` milestone release of **Karu** with OpenAPI 3.1, per-`App` observability, readiness probes, standalone Reverb server, full driver contract suites, and security hardening.

### Added

- **OpenAPI 3.1 (`karu.openapi`):** Automatic route/schema introspection from inline typed path params, Pydantic inputs, and `.openapi(...)` metadata; built-in `/openapi.json` plus optional Swagger UI / Scalar docs (`OpenAPIConfig`), and `openapi:export` CLI command.
- **Metrics & Tracing (`karu.metrics`, `karu.tracing`):** Per-`App` zero-global Prometheus `/metrics` (`MetricsConfig`, optional bearer auth, HTTP/DB pool/queue collectors), `RecordingTracer`, per-`App` `OTelTracer` (`OTelConfig` / `TRACING_*` env auto-wiring), automatic HTTP/DB/HTTP-client/queue spans, and W3C `traceparent` extraction/injection (`TRACING_IGNORE_INCOMING_HEADERS`).
- **Readiness Probes & Standalone Reverb:** Opt-in `Routes(ready="/ready")` readiness probe checking DB/Redis connectivity and returning `503` during graceful shutdown drain; standalone `reverb:start` console command.
- **Database:** Migration concurrency locking in `Migrator.run()` and `DB.use_write_pdo()`.
- **Reusable Driver Contract Suites (`karu.testing.contracts`):** Added contract suites for `cache`, `session`, `queue`, `mail` (including live SMTP), `hash`, and `auth` `Users` providers alongside DB, schema, model, storage, rate, and broadcast contracts.

### Changed & Hardened

- **Fail-closed `TRUSTED_PROXIES` default:** `ServerConfig.trusted_proxies` now defaults to `()` instead of `("*",)` so untrusted `X-Forwarded-*` headers are never trusted by default.
- **Graceful worker & server shutdown:** Wired `SERVER_WORKERS` and `SERVER_SHUTDOWN_TIMEOUT` in `serve`, and bounded `Worker.run()` graceful shutdown waits.
- **Lean base packaging:** Base `import karu` stays free of optional extras (`sqlalchemy`, `alembic`, `redis`, `opentelemetry`, etc.).
- **Config exports:** Exported `OTelConfig` from `karu` and `FilesystemsConfig`, `InertiaConfig`, `MailConfig`, `RedisConfig`, `ViewsConfig` from `karu.config`.

## [0.0.1] - 2026-12-21

Initial experimental release of **Karu** *(கரு)* — a full-stack, async-first Python 3.12+ web framework.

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

[0.2.0]: https://github.com/antosubash/karu/releases/tag/v0.2.0
[0.1.0]: https://github.com/antosubash/karu/releases/tag/v0.1.0
[0.0.1]: https://github.com/antosubash/karu/releases/tag/v0.0.1
