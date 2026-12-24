# Changelog

All notable changes to **Karu** are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **AI agents (`karu.ai`, optional extra `karu[ai]`):** Pydantic AI agents get the app's model (`AI_MODEL`, `Options(ai_model=...)`), its API keys from `.env`, and its tracer through the `ai.Karu()` capability. `ai.chat()` streams answers in the Vercel AI SDK's format and saves the conversation, also when the client leaves halfway. Conversations are kept in SQLite or PostgreSQL (`ai.conversations_migration()`, `ai:prune`) and belong to one user. Tests use `client.fake_ai()` and `contract_conversation_store`. The starter app has a chat page.

## [0.2.0] - 2026-12-24

Feature-complete `v0.2.0` release of **Karu** adding scoped feature flags, multi-channel notifications, full-text and vector search, realtime live Inertia props, durable replayable workflows with v2 primitives, OpenAPI AST introspection, expanded CLI generators & `docs:search`, full `.env`/`Config` wiring, Playwright browser E2E, and CI/release hardening.

### Added

- **Scoped Feature Flags (`karu.feature`):** Per-`App` `FeatureManager` with `UnitScope`-isolated memoization, `MemoryFeatureStore`, `DatabaseFeatureStore` (`features_migration()`), `feature.for_everyone()` to activate, deactivate or forget a flag for every stored scope, `RequireFeature` route middleware, `feature:purge` CLI command, `FeatureFake`, and `contract_feature_store`.
- **Notifications (`karu.notification`):** Multi-channel `NotificationManager` (`mail`, `database` with `notifications_migration()`, `broadcast`, `ShouldQueue`), custom channels, `NotificationFake`, and `contract_notification_channel`.
- **Full-Text & Vector Search (`karu.search`, `karu.db`):** `SearchManager` with 4 engines (`Null`, `Memory`, `Database` with `search_documents_migration()`, `PgVector` with `pgvector_documents_migration()`), model lifecycle auto-sync, `without_syncing_to_search()`, `search:import` / `search:flush` / `search:status` CLI commands, `SearchFake`, `contract_search_engine`, and `Query.where_full_text()` / `Query.order_by_vector_distance()`.
- **Realtime Live Inertia Props (`karu.inertia`):** `karu.inertia.live()` (`LiveProp`) and `broadcast_live()` over Reverb, starter `useLiveProps.ts` React hook (defaulting to `/ws` to match `reverb:start`), and `AssertableInertia.has_live()`.
- **Durable Workflows (`karu.workflow`):** Deterministic replayable `karu.workflow` (`Workflow`, `WorkflowContext`, `WorkflowManager`, `MemoryWorkflowStore` / `DatabaseWorkflowStore` with `workflows_migration()`, persistent per-run `WorkflowRun.queue`, `workflow.run` / `workflow.step` tracing spans, `workflow:list` / `workflow:inspect` / `workflow:cancel` / `workflow:retry` CLI, `WorkflowFake`, `contract_workflow_store`).
- **Workflow v2 Primitives (`karu.workflow`):** Per-step `tries`/`backoff`/`timeout` and `ctx.fatal()` (`FatalStepError`), deterministic `ctx.parallel()`, typed `Inbox[T]` (`receive()`/`drain()`), HMAC-signed `ctx.claim_token()` / `verify_claim_token()` / `resume_with_token()`, and `RunSummary` / `RunFilter` / `WorkflowManager.runs()`.
- **Workflow operations (`karu.workflow`):** `ctx.resume_url()` and `resume_routes()` for signed links that resume a run (`GET` asks for confirmation, only `POST` resumes), the events `RunCompleted`, `RunFailed` and `RunCancelled`, `workflow:recover` to queue runs again that lost their queue job, and `workflow:prune` to delete old finished runs. A custom `WorkflowStore` needs the new `list_stranded` and `prune_runs`.
- **Debounced jobs (`karu.queue`):** `@job(debounce_for=..., max_wait=...)` with an optional `debounce_id()` runs only the latest of several dispatches. The state is kept in the cache, so shared queues need a shared cache store.
- **OpenAPI AST Introspection & CLI Generators (`karu.openapi`, `karu.scaffold`, `karu.docs`):** Automatic OpenAPI introspection for in-body `r.validate()` / `r.validate_query()` calls and route/stack middleware (`Authenticate`, `Throttle`, `HandlePrecognition`); `make:notification`, `make:workflow`, `make:mail`, and `make:policy` generators; and standalone/app `docs:search` (`karu.docs.search_docs()`).
- **Config Wiring, Middleware & Helpers:** Full `.env`/`Config` wiring (`FeaturesConfig`, `SearchConfig`, `WorkflowConfig`, `MetricsEnvConfig` with `METRICS_*` & `SecretStr` auth token, `OpenAPIEnvConfig` with `OPENAPI_*`, `S3_FORCE_PATH_STYLE`, `LOG_FORMAT`, `LOG_ACCESS_LEVEL`, `TRACING_SAMPLE_RATIO`, `TRACING_HEADERS`, `TRACING_IGNORE_INCOMING_HEADERS`) and `Callable[[App], ...]` store/engine factories on `Options`; `PreventStaleDatabaseReads`, `MiddlewareStacks.reverb`, and `karu.str.plural()` / `karu.str.singular()`.
- **Contract Coverage & Playwright Browser E2E:** Expanded driver contract suites (`FailoverStore`, `PgVectorSearchEngine`), Playwright browser E2E suite (`tests/e2e/`) with a CI `e2e` job, and expanded utility module unit tests.

### Changed & Hardened

- **Workflows survive dead workers:** A worker now leases the run it is working on (`lease_token` / `leased_until` on `workflow_runs`), so a run whose worker died continues when the queue redelivers its job, and `workflow:retry` accepts any run that hasn't completed and that no live worker holds. A worker that dies can no longer lose a signal it was reading or start a child workflow twice. Using a step name or an explicit `key=` twice in one run fails the run instead of silently replaying the first result. `WORKFLOW_STORE` defaults to `database` (add `workflows_migration()`), and to `memory` in tests.
- **Search index no longer receives hidden or encrypted columns:** `search:import` indexed raw database rows, so `model.hidden()` columns such as password hashes reached the search engine. It now hydrates models (skipping soft-deleted rows, and using the model's own table) and indexes `to_searchable_array()`. Automatic sync, `search.index()` and `search:import` all drop a model's own `hidden()` and `encrypted()` fields from its document. If you indexed models with a pre-release build, run `search:flush` and then `search:import`.
- **Social login errors:** An unreachable provider, a response that is not JSON, and a login the person cancelled (`error=access_denied`) now raise `OAuthError` (400) with a clear message instead of a server error or a misleading one. A provider response without a user id is refused; before, it gave an empty id (or `"None"` for GitHub), which could match the wrong account.
- **Runtime fixes & modularity:** `useLiveProps.ts` defaults to `/ws` matching `reverb:start`, `App.close()` cleans up all cache stores, and `karu.search` engines were split into focused modules with SQL pagination pushdown.
- **App layout:** `karu new` and the starter app now use `app/routes/{web,api,channels}.py`, `app/database/{migrations,seeders,factories}/`, `app/commands/`, `app/jobs/`, `app/events/`, `app/listeners/`, `app/services.py` and `tests/feature/`, and the full-stack template ships `AGENTS.md`. The `make:*` commands write to these folders, and `make:command`, `make:job` and `make:seeder` now register what they create. They refuse names that would stop the app from starting (Python keywords, or a command or seeder name already in use). Existing apps that keep `app/migrations/` directly under `app/` keep generating there.
- **`cache.flexible()` survives a cancelled caller:** When several callers waited for the same value and the one computing it was cancelled, the others failed with `CancelledError`. Now one of them computes it.
- **Startup, logging and console fixes:** When startup fails, the shutdown hooks that a package registered after its startup hooks are skipped if those never ran. Records sent through Python's `logging` reach the app logger in `main.py` commands and ASGI servers. Console options that take a value according to the command's `usage` accept `--times 3` as well as `--times=3` in `c.options`; list them in `value_options` when `usage` doesn't show it.
- **Several server workers:** New apps have a `create_app()` factory in `app/bootstrap.py` for `uvicorn app.bootstrap:create_app --factory`.
- **Typed `@job`:** A decorated class keeps its type, and a decorated function is typed as a factory for its job.
- **Unsupported databases stop startup:** A `DB_URL` or `DB_READ_URLS` with an unknown scheme, such as `mysql://`, now fails at startup instead of at the first query.
- **Workers keep long jobs and survive outages (`karu.queue`):** A worker renews the reservation of a running job, so a job that takes longer than `QUEUE_RETRY_AFTER` no longer runs twice. A worker whose reservation has lapsed no longer settles the job's chain, batch or unique lock. A job that kills its workers fails after its `tries` instead of being started forever, and so does a stored job that can't be read. An unreachable queue no longer ends `queue:work`. With `--concurrency`, free slots take new jobs while a long one runs, and a sync job that hangs no longer blocks the ones after it. A job that raises `CancelledError` fails instead of stopping the worker. A job that a stopping worker interrupts is queued again at once and keeps its tries. `queue:clear` leaves jobs that are running alone.
- **Jobs get the arguments they declare:** Job arguments and queued events are converted back to their annotated types, including nested dataclasses, Pydantic models (with their aliases) and enums. A queued listener for a base class gets the subclass that was dispatched. A job or event that holds a Pydantic `SecretStr` is refused, because JSON would store asterisks.
- **Queue fixes:** `QUEUE_DEFAULT` and `QUEUE_TIMEOUT` now apply to every job that sets no `queue` or `timeout`, built-in ones included. `QUEUE_TIMEOUT`, `QUEUE_RETRY_AFTER` and a job's own `timeout` must be above zero. Two kinds of unique job may use the same ID. On the `sync` queue a failing chain step runs once, and `bulk` and batches run every job before raising the first error. `queue:retry` runs a job of a cancelled batch, and `queue:retry all` goes on past a job it can't retry, for example because its connection no longer exists. A chain that stops at a unique job that is already queued logs it and runs its catch callbacks. The database queue follows the order of `--queue=high,default`. `make:job` accepts `--force`. Redis no longer fails when thousands of delayed jobs come due at once.
- **Scheduler fixes:** A scheduled command no longer shuts down `schedule:work`. A slow task no longer makes the next minutes late or skipped, so use `without_overlapping()` for a task that must not overlap itself. An error in a filter, a lock or an event listener fails one task instead of the whole run. `when()` and `skip()` accept async functions, which used to count as true every time. Sync functions run in a thread, so a slow one doesn't hold up the others. The same function scheduled twice no longer shares one lock.
- **Process timeouts (`karu.process`):** `timeout()` and `idle_timeout()` also end a command whose background child keeps the output open, and an error in an output callback stops the process instead of leaving `run()` waiting.
- **Breaking: `QUEUE_DEFAULT` takes effect:** The setting was ignored before. If your app sets it, jobs that are already queued are still on `default`, and so are workflow runs in progress. Run `queue:work --queue=<name>,default` until they are done.
- **Breaking: queue and scheduler interfaces:** A custom queue driver's `ack()` and `release()` return whether the reservation was still held, and `fail()` returns an empty string if it wasn't; `runs_inline = True` replaces `supports_retry = False`; `retry_after` and `renew()` (`Renewer`) are optional. `ScheduledTask.is_due()` is async and `Schedule.due_tasks()` is gone. `execute_envelope()` no longer takes `executor`, `on_outcome`, `tracker` or `log_lifecycle`. A sync function in `Schedule.call()` runs in a thread without an event loop; make it `async def` if it calls asyncio. Jobs without a queue have `queue = None` until they are dispatched.
- **Breaking: Python names for modules, routes and requests:** Change these when you upgrade from `0.1.0`:
  - `karu.str`, `karu.json` and `karu.date` are now `karu.strings`, `karu.jsonlib` and `karu.dates`, so they no longer hide Python's own names. The response builder `karu.web.json()` is now `json_response()`.
  - A wildcard route parameter is written `{path:path}` instead of `{path...}`. The old form stops startup with the new spelling.
  - `abortf()` is gone: use `abort(404, f"...")`.
  - Functions that take the request name it `request` instead of `r`, which matters where you pass it by keyword: `inertia.render(..., request=request)`.
- **Breaking: `StartupError` is an `ExceptionGroup`:** `except*` works on it and its traceback shows every collected error. It no longer accepts an empty list, and a subclass with its own arguments must override `__new__` instead of `__init__`. `errors` still works and is the same as `exceptions`.
- **Breaking: Resend removed:** `ResendTransport`, `MAIL_MAILER=resend` and `RESEND_API_KEY` are gone, because Karu no longer ships integrations that need an outside service (see the scope in `docs/implementation-plan.md`). Use `smtp` with your provider's SMTP server, or register your own `Transport` with `Options(mailers=...)`.
- **Pydantic 2.11:** Karu now needs `pydantic>=2.11`.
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
