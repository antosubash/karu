# Karu Codebase & Gap Audit (`v0.2.0`)

Baseline audit of the Karu repository updated for `v0.2.0`.

## 1. Current Inventory

- **`packages/karu/src/karu/`:** 412 `.py` files, 57,749 LOC (+ 19 frontend/skill template files in `_starter_template/`, 10 bundled `.md` guides in `docs/`, `py.typed`)
- **`starter/`:** 17 `.py` files, 487 LOC
- **`tests/`:** 110 `test_*.py` files (+ `conftest.py`), 939 test functions, 36,191 LOC
- **File size limit:** Raised to **600 LOC** (`MAX_FILE_LINES = 600` in `tests/test_maintainability_invariants.py`, `AGENTS.md`).

### Shipped Subsystems

| Area | Packages | Status |
| --- | --- | --- |
| Core Spine | `app`, `options`, `package`, `runner`, `_boot*`, `_internal`, `background`, `finish`, `once`, `errors`, `json` | Shipped |
| Config & Utils | `config`, `log`, `crypt`, `date`, `str`, `number`, `numeric`, `lottery`, `inspiring` | Shipped |
| HTTP & ASGI | `web`, `routing`, `middleware`, `urls`, `cookie` | Shipped |
| Realtime | `reverb` (`ChannelHub`, bounded outboxes, resume), `broadcast` (`local`/`redis`/`log`/`null`) | Shipped (single-node + Redis pub/sub) |
| Data & ORM | `db` (`sqlite`, `postgres`, replicas, sticky writes), `schema`, `migrate`, `model` (10 relation types), `pagination`, `factory`, `seed` | Shipped |
| Security & State | `validation` (Pydantic v2, Precognition), `session` (5 stores, CSRF), `cache` (6 stores, `flexible`, `memo`, locks), `redis`, `rate`, `hash`, `auth` (`SessionGuard`, `ViaGuard`, `Ability`, `auth.social`) | Shipped |
| Frontend & CLI | `view`, `vite`, `head`, `inertia` v3 (+ SSR), `scaffold` (`karu new`, `make:*`), `console`, `cli` | Shipped |
| Async & I/O | `event`, `task`/`Tick`, `queue` (6 drivers including `SQSDriver`, unique jobs, chains/batches, `Worker`), `workflow` (durable replayable workflows, `MemoryWorkflowStore`/`DatabaseWorkflowStore`, `workflow:*` CLI), `schedule`, `storage` (`Local`/`Memory`/`S3`), `httpclient`, `process`, `mail` (6 transports including `SESTransport`), `feature` (scoped feature flags), `sms` (`Memory`/`Log`/`Twilio`/`Vonage`), `slack` (`Memory`/`Log`/`Webhook`/`Api`, `VerifySlackSignature`), `notification` (`mail`/`database`/`broadcast`/`sms`/`slack`, `ShouldQueue`), `search` (`Null`/`Memory`/`Database`/`PgVector`/`Meilisearch`/`Typesense`/`Turbopuffer`, `search:*` CLI) | Shipped |
| Testing & Docs | `testing` (`TestClient`, `call_asgi`, `live_server`, `RefreshDatabase`, `two_apps`, 13 fakes, 22 contract modules), `docs` (10 guides) | Shipped |

---

## 2. Shipped-Code Gaps & Bugs (Immediate Fixes)

- [x] **Wire `SERVER_WORKERS` and `SERVER_SHUTDOWN_TIMEOUT` in `ServeCommand`**
  - `packages/karu/src/karu/console/builtin.py` (`ServeCommand`) builds `uvicorn.Config(...)` without passing `workers=cfg.server.workers` or `timeout_graceful_shutdown=cfg.server.shutdown_timeout`, even though both are parsed in `ServerConfig` and `SERVER_WORKERS` is validated by `broadcast/_boot.py`.
- [x] **Bound `Worker.run()` graceful shutdown wait**
  - `packages/karu/src/karu/queue/worker.py` awaits `asyncio.gather(*in_flight)` unboundedly on shutdown. One hung job blocks worker exit indefinitely; add a configurable `shutdown_timeout` that cancels hung in-flight tasks and requeues/fails them cleanly.
- [x] **Fix stale documentation metadata**
  - Updated `packages/karu/src/karu/docs/`, `README.md`, `starter/README.md`, `CHANGELOG.md`, and `.agents/skills/` for `v0.2.0` (eliminating earlier `v0.0.1`/`v0.0.2`/`v0.1.0` drift).
- [x] **Reconcile unwired optional extras in `packages/karu/pyproject.toml`**
  - Wired `karu[otel]` (`OTelTracer` + `TRACING_*`), added `otel` to dev extras, and dropped dead `mysql` and `websockets` extras (PostgreSQL + SQLite only).
- [x] **Add `reverb:start` CLI command**
  - `reverb` and `broadcast` ship, but there is no standalone `reverb:start` command yet (`docs/implementation-plan.md` specifies `reverb:start`).

---

## 3. Missing Reusable Contract Suites (`karu.testing.contracts`)

Existing contracts: `db_core`, `db_query`, `db_schema`, `model`, `storage`, `rate`, `queue_batches`, `broadcast`, `broadcast_cluster`, `two_node`.

Missing driver contract suites:

- [x] **`karu.cache` contract:** `Store` / `PruningStore` / `AtomicLock` behavior across `memory`, `file`, `database`, `redis`, and `failover`.
- [x] **`karu.session` contract:** `Store` read/write/destroy/expiry behavior across `cookie`, `memory`, `file`, `database`, and `redis`.
- [x] **`karu.queue` driver contract:** Full `Driver` push/pop/ack/release/retry/failer behavior across `memory`, `database`, and `redis` (currently only `contract_batch_repository` exists).
- [x] **`karu.mail` & `karu.hash` contracts:** `Transport` contract (`memory`, `log`) and `Hasher` contract (`argon2`, `bcrypt`).
- [x] **`karu.auth` `Users` contract & live `smtp` mail contract:** Reusable `Users` provider contract and live Mailpit/SMTP transport contract run.

---

## 4. Production & Ecosystem Gaps (Roadmap / Follow-Up Issues)

- [x] **OpenAPI 3.1 / Swagger / Scalar:** Route request/response schema introspection and OpenAPI document generation.
- [x] **Readiness vs Liveness Probes:** `/up` in `web/kernel.py` short-circuits to static `200 "ok"` before middleware/DB/lifespan state; add a readiness endpoint checking DB/Redis connectivity and returning `503` during graceful shutdown drain.
- [x] **Migration Concurrency Lock:** `Migrator.run()` lacks an advisory/cache lock to prevent concurrent deploys from racing migrations.
- [x] **Observability & OpenTelemetry:** Prometheus `/metrics` (HTTP latency, DB pool saturation, queue depth) and an actual OTel `TracerProvider` adapter + DB/queue/HTTP client span instrumentation.
- [x] **Fail-Closed `TRUSTED_PROXIES` Default:** `ServerConfig.trusted_proxies` defaults to `("*",)` (only logging a warning in `production`); consider failing closed or defaulting to `()`/`("127.0.0.1", "::1")`.

---

## 5. `v0.2.0` Packages — All Shipped

All planned `v0.2.0` packages from `docs/implementation-plan.md` are now implemented:

- [x] `karu.feature` (scoped feature flags, `MemoryFeatureStore`/`DatabaseFeatureStore`, `feature:purge`)
- [x] `karu.sms`, `karu.slack`, `karu.notification` (`mail`/`database`/`broadcast`/`sms`/`slack`, `ShouldQueue`), and `SESTransport`
- [x] `karu.search` (`Null`/`Memory`/`Database`/`PgVector`/`Meilisearch`/`Typesense`/`Turbopuffer`, `search:*` CLI) + `Query.where_full_text` / `Query.order_by_vector_distance`
- [x] `karu.inertia.live()` / `broadcast_live()` + `useLiveProps`
- [x] `SQSDriver` (`karu.queue.SQSDriver`, AWS SQS JSON 1.0 + SigV4 over `karu.httpclient`) and durable `karu.workflow` (`Workflow`, `WorkflowContext`, `WorkflowManager`, `MemoryWorkflowStore`/`DatabaseWorkflowStore`, `workflow:*` CLI, `WorkflowFake`, `contract_workflow_store`)
- [x] Full `.env`/`Config` wiring & `Callable[[App], ...]` store/engine factories (`FeaturesConfig`, `SMSConfig`, `SlackConfig`, `SearchConfig`, `WorkflowConfig`, `SQS_*`, `AWS_SES_*`, `S3_FORCE_PATH_STYLE`, `LOG_FORMAT`, `LOG_ACCESS_LEVEL`, `TRACING_SAMPLE_RATIO`, `TRACING_HEADERS`), `RequireFeature`, `workflow.run`/`workflow.step` tracing spans, and CI/release hardening (`pgvector/pgvector:pg17`, live Postgres/pgvector coverage, optional-extra isolation tests, `release.yml` pytest gate)
