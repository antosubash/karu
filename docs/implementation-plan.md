# Karu — Architecture & Implementation Plan

> **How to read this:** [Scope](#scope) and [Remaining work](#4-remaining-work) are current as of 2026-12-24 and say what Karu will and won't build. Sections 1 to 3 are the original design; where they differ from the scope, the scope wins. For the API as it is today, see [`packages/karu/src/karu/docs/documentation.md`](../packages/karu/src/karu/docs/documentation.md).
>
> **Reference baseline:** Explored directly from local checkouts of the framework linked in the [README](../README.md): its starter application (`v0.4.0` / `0.x` @ `595768d`) and its framework module (`v0.4.0` / `0.x` @ `acdf46ef`). This document calls them the reference starter and the reference framework.

This document defines the architecture, approved hybrid Python stack, complete subsystem mapping, and phased implementation roadmap for **Karu (கரு — *"core, kernel, essence"*)** — a full-stack, async-first Python web framework.

---

## Scope

Karu is a learning experiment. It carries over the reference framework's design, not its full feature list. A feature belongs in Karu when it teaches something about the design and runs without outside help.

**The rule:** everything in Karu works on one machine with Python and SQLite, or PostgreSQL. No feature needs an account with, or a server from, someone else, and the remaining work adds no Python packages, with two exceptions, both optional extras. Localization uses Babel (`karu[i18n]`). `karu.ai`, approved on 2026-12-24, needs Pydantic AI (`karu[ai]`) and a model, from a provider or running on your own machine.

| Status | What |
| --- | --- |
| **In scope** | The app core, HTTP, database and models, validation, auth, sessions, cache, storage on local disk, views and Inertia, events, queues, scheduling, workflows, broadcasting through Karu's own WebSocket server, feature flags, localization, notifications (mail, database, broadcast), search on the app's own database, mail |
| **In scope, optional extra** | AI agents on Pydantic AI: model configuration, saved conversations, streaming chat, a test fake. Approving tool calls through workflows and semantic search may follow |
| **Optional adapters, kept as they are** | Redis, S3-compatible storage, SMTP, social login, OpenTelemetry export. All are off by default, and no new work is planned on them |
| **Out of scope** | SMS, Slack, Amazon SQS, Amazon SES, Resend, Meilisearch, Typesense, Turbopuffer, MySQL, compatibility with the Echo client |
| **Not planned, could fit later** | Pausing and restarting queue workers, debounced search updates, markdown mail, request-only channel authorization (`private_request`, `presence_request`), `attach_to` / `detach_from`. Add one when an app needs it |

The integrations in the "out of scope" row that existed were removed in [step 1](#step-1-remove-the-outside-service-integrations-done). An app can still add its own through the mail `Transport`, queue `Driver`, `SearchEngine`, and `NotificationChannel` protocols.

---

## 1. Architectural Analysis of the Reference Baseline

The reference framework contains **126,434 LOC** of non-test Go source across **37 root source files** (9,742 LOC) and **60 subdirectories** (including `internal/` and 12 `*test` packages), built on roughly **19 direct third-party dependencies** (`pgx`, `mysql`, `sqlite`, `go-redis`, `godotenv`, `cors`, `mimetype`, `go-pluralize`, `opentelemetry`, `x/crypto`, `x/net`, `x/sys`, `x/term`, `protobuf`, `go-cmp`).

The reference starter is a lean, batteries-included full-stack starter application with React + TypeScript + Tailwind + Inertia v3 + Vite Plus + bundled `.agents/skills/`.

### Five Core Architectural Pillars

1. **Zero global state (`internal/scope`, `scope.go`)**
   - Every unit of work — HTTP request, queued job, console command, scheduled task, workflow step, or test client — runs with an isolated `appScope` (or `requestScope` for HTTP requests).
   - That scope carries the `App` reference, `Config`, controllable `Clock`, `Services`, memoized per-request values (`Once` / `OnceFor`), memoized cache reads (`cache.Memos`), feature flag evaluation cache, request-scoped URL root, and active database transaction / write-tracking state.
   - Because nothing lives in package globals, every test builds an independent `App` via `tests.New(t)` and runs in parallel with isolated routes, config, clock, sessions, and database transactions.

2. **Explicit application wiring (`bootstrap/app.go`, `Options`)**
   - `bootstrap/app.go` returns a single `Options` struct listing routes, middleware (four stacks: `Global`, `Web`, `API`, and `Reverb` for `reverb:start`), users, views, errors, password rules, head config, logger/log handlers, drivers, query listeners, cache/session stores, DB, migrations, schema dumps, seeders, morphs, searchable models, commands, listeners, features, mailers, jobs, workflows, `Register`, `Services`, queue connections, notification channels, social providers, HTTP client customizer, lottery, ticks, schedule, and tracer provider. Maintenance mode (`down`/`up`, `PreventRequestsDuringMaintenance`) was removed in `v0.3.0`.
   - Boot sequence:
     1. **Configuration**: Locate app root, read `.env` + environment, run `Configure(cfg, env)`.
     2. **Packages register**: Call each `Package.Register(registrar)` in listed order (running any child packages registered via `Registrar.Packages` right after their parent).
     3. **Application registers**: Run `Register(registrar)`, build default middleware (`Global`, `Web`, `API`, `Reverb`), apply package middleware, then apply app `Middleware` last; register routes; initialize DB/cache/session/queue/search/mail/workflow subsystems lazily where possible.
     4. **Fail-fast validation**: Collect **all** invalid env vars, route conflicts, health-route collisions, duplicate commands/features/user providers, missing job registrations, and package startup errors into one joined error and exit before serving any request.
     5. **Services**: Construct `services.New(env, app)` once and attach to the `App` (along with any package-owned startup builders registered via `Builder[T]`).

3. **First-class Package system (`package.go`)**
   - Any type implementing `Register(app *Registrar) error` can contribute settings, services, routes (`Web`, `API`, `Bare`, `Channels`), middleware, views, embedded assets (served at `/vendor/<ns>/<path>` with content hashes), migrations, seeders, commands, jobs, workflows, schedule, listeners, ticks, feature flags, errors (`Ignore`, `DontFlash`, `Render`), log handlers, and custom stores/drivers/mailers/search engines/notification channels.
   - Packages can also bundle child packages via `Registrar.Packages(...)` (deduplicated by type, executed parent-then-child) and expose extensible startup builders via `karu.builder(registrar, T)` that are automatically registered as services after registration finishes.
   - Application options always apply after packages, so an app can override or remove anything a package adds. `Register` must be idempotent.

4. **Direct, thin, idiomatic design**
   - **HTTP kernel**: Global middleware (security headers, trusted hosts, CORS, trim strings, convert empty strings, method spoofing) runs before routing; `TrimStrings` and `ConvertEmptyStrings` transform JSON bodies as well as form input and support wildcard `except` paths. Route-group middleware (`web`: cookie encryption, session, CSRF returning `403` + `X-CSRF-Error: token-mismatch` rather than `419`, auth, Inertia; `api`: stateless JSON errors; `bare`: unprefixed/minimal) runs after routing; `fallback` handles `GET`/`HEAD` only. Unit-of-work `karu.on_finish` / `karu.on_finish_for` callbacks run before the response is sent (and at the end of commands, jobs, scheduled tasks, and ticks); `request.after_response` (renamed from `r.OnFinish`) runs quick cleanup after flushing the response; `request.background` runs supervised post-response work (after transaction commit, waited on during shutdown and tests).
   - **Stateless ORM**: Plain structs with an optional lightweight `model.Model` value/mixin (holding only a weak pool ref and an immutable loaded-relations set — still no ActiveRecord base class, no code generation, and no stateful session/identity map) enabling `relation_loaded()`, accurate `load_missing`, and connection-aware `model.is_same()`. Immutable query builder, fluent `schema.Blueprint` with SQLite table-rebuild emulation, forward-only transactional migrations (no `down` method; `NoTransaction` opt-out for concurrent index builds/backfills).
   - **Typed validation & Precognition**: Structs with `Rules()` and `Sometimes[T]` (distinguishing omitted keys from explicit `null` in `PATCH` requests), automatic type checking, async DB `Unique`/`Exists` rules, inline `rule.field(...)` arguments on `await request.validate(cls, ..., bag=)` / `await request.validate_query(cls, ...)` / `validate_request(request, cls, ...)`, built-in **Precognition** (`Precognitive()` route/group, `Precognition-Validate-Only`, `request.is_precognitive()`, `204` live validation), and 422 JSON vs redirect-back-with-errors/old-input responses.
   - **Explicit authentication contracts**: User models explicitly implement `auth.Authenticatable` (and `auth.MustVerifyEmail` when using email verification) instead of relying on field-name reflection.
   - **Lean resource handlers**: Flat packages under `handlers/<resource>/` with `Index`, `Create`, `Store`, `Show`, `Edit`, `Update`, `Destroy` (sub-resources instead of custom verbs). Reusable multi-step domain logic lives in plain functions under `actions/`.

5. **Built-in modern full-stack ecosystem & AI-ready docs**
   - First-party Inertia v3 + Vite + Tailwind + Head/JSON-LD, built-in local Reverb WebSocket server, durable replayable `workflow` engine running on existing queue workers, structured concurrency `task` package, and 70+ Markdown docs bundled right inside the module alongside starter `.agents/skills/`.

---

## 2. Architectural Decisions — Approved Hybrid Stack

Unlike Go (which has a broad stdlib for HTTP/SQL/logging/templates), Python excels through battle-tested, often Rust-accelerated ecosystem libraries. Karu therefore follows a **Hybrid ("Karu Spine + Best-in-Class Python Engines")** architecture with strict library boundaries. Following the 5-member Architecture Council review, full 60-package parity with the reference framework (126k LOC) is realistically estimated at **~45–75k Python LOC**; **`v0.1.0` (~15–25k LOC)** targets a cohesive full-stack core covering Phases 0–4 + core Phase 5a + core Phase 6, with `workflow`, embedded `reverb`, `feature`, `notification`, and database `search` following in **`v0.2.0`**. Full parity is no longer a goal; see [Scope](#scope).

| # | Decision | Approved Choice | Rationale |
| --- | --- | --- | --- |
| 1 | **Workspace layout** | Single `uv` workspace monorepo (`/home/anto/Repos/karu`) with `packages/karu/` (core framework + CLI + bundled `docs/`) and `starter/` (grown incrementally starting in Phase 1 as a living integration fixture). | Atomic cross-cutting changes across framework, CLI, docs, and starter; wheel bundling of `starter/` templates is tested outside the repo before release. |
| 2 | **Brand, import & CLI** | Distribution `karu`, import `karu` (`from karu import App, Options, web, routing, model, db, inertia, auth, queue`), CLI `karu` (`karu new <app>`; app commands via `python main.py serve`, `python main.py migrate`). | Independent Tamil brand (*கரு — core/kernel*), zero trademark overlap with the reference, crisp 4-letter CLI and import, available on PyPI. |
| 3 | **Runtime & HTTP boundary** | Pure ASGI 3.0 `Kernel` (with full `lifespan` + `async with app:`), custom `Router`, `HandleCORS`, `TrustHosts`, SSE, and `/storage` served by `uvicorn[standard]` (`proxy_headers=False`) or `granian`. **Starlette is restricted strictly to stateless primitives:** `Headers`, `MutableHeaders`, `QueryParams`, `FormData`, `URL`, `UploadFile`, `FormParser`, `MultiPartParser`, `FileResponse`, and `WebSocket` (`MultiPartException` is caught and translated to Karu errors at the `web/form.py` boundary). **Banned:** `BaseHTTPMiddleware`, `StaticFiles`, `CORSMiddleware`, `TrustedHostMiddleware`, Starlette `Router`, FastAPI, and Django. | Avoids `BaseHTTPMiddleware` `ContextVar`/SSE breakage (+100–300 µs/req), prevents `StaticFiles` missing `CSP: sandbox`, fixes origin-reflection bugs, and guarantees full ownership of streaming `BoundedReceive` (`Limits.body`/`Limits.uploads`, `SERVER_BODY_TIMEOUT`, 64 KiB peek+replay), middleware order, `on_finish`/`after_response`/`background`, and `http.disconnect`. |
| 4 | **Python & toolchain** | **Python 3.12+** (tested on 3.12, 3.13, 3.14), `uv` (`--frozen`), `hatchling`, `ruff` (incl. `"S"` bandit rules), `ty`, `pytest` + `pytest-asyncio` (strict function loop scopes, `filterwarnings = ["error"]`) + `pytest-xdist` + `pytest-randomly` + `pytest-timeout` + `pytest-cov`. | Uses PEP 695 generics, `type` aliases, `asyncio.TaskGroup`, `ExceptionGroup`, and `tomllib`. Runtime class arguments are mandated anywhere Python erases generics (`karu.builder(r, Checks)`, `karu.services_of(Services)`, `auth.user(User)`, `await request.validate(UpdatePost)`). |
| 5 | **Context & lifetime ladder** | Zero global singletons: **never** call `structlog.configure()`, `structlog.contextvars.*`, `trace.set_tracer_provider()`, or `dotenv.load_dotenv()`. Lifetime ladder: `App` → `AppLifespan` (`AsyncExitStack`) → `UnitScope` (`__slots__`, lazy `None` fields in ONE `ContextVar`) → `Request` → separate `_tx_scope` `ContextVar` (per-tx lock / fail-fast on concurrent query) + copy-on-write `_log_attrs` tuple → `BackgroundUnit` (drops live ASGI `Request` & `_tx_scope`, fresh `Finisher`/`OnceStore`). `on_finish()` snapshots context with `_tx_scope` cleared and invokes async callbacks via `asyncio.create_task(cb(), context=snap)`. | Prevents `asyncio.TaskGroup` shallow-copy mutation races across sibling tasks, stops concurrent DB query crashes inside a single transaction, and isolates multiple `App` instances concurrently in parallel tests. |
| 6 | **Database, Alembic, SQLite & ORM** | **SQLAlchemy Core + local Alembic `Operations(MigrationContext.configure(sync_conn))`** inside `run_sync` *(never global `alembic.op`, never SQLAlchemy ORM)*. Flyweight `sa.Table`/`sa.Column` registry, static CRUD fast paths, `= ANY(:ids)` on Postgres / 500-item chunking on SQLite, `conn.stream()` for `cursor()`, custom `>1s` idle ping on pool checkout (`pool_pre_ping=False`), `async_creator` for dynamic DB passwords. SQLite uses `isolation_level = None` + `BEGIN` listeners + WAL + `busy_timeout=5000`. **Lost-connection retry policy:** auto-retry once on connection acquisition and read queries outside transactions; **never** silently replay ambiguous writes unless explicitly opted in as idempotent. `RefreshDatabase` exposes `as_committed` + `statement_savepoints` attributes and strips replicas. | Gets dialect compilation and SQLite table rebuilds without ORM session/identity-map traps, prevents `_compiled_cache` poisoning and silent duplicate writes, and keeps transactional tests faithful to production commit semantics. |
| 7 | **Validation & JSON perf** | **Pydantic v2 (`pydantic-core`, Rust)** with real generic `Sometimes[T]` wrapper (`UNSET` sentinel, `__get_pydantic_core_schema__`), shared `karu._internal.json` encoder (`pydantic_core.to_json`/`from_json`), lazy `TrimStrings`/`ConvertEmptyStrings` registered on `Request` (avoids 10–20× JSON double-parsing via `str_strip_whitespace=True` feeding raw bytes to `validate_json()`), and two-phase validation (authz → sync `pydantic-core` → async DB `Unique`/`Exists` only on passing fields/containers). | Native Omitted vs explicit `null` support across `BaseModel`, `@dataclass`, `db.values()`, and `db.JSON`, with minimal CPU/allocation overhead. |
| 8 | **Ecosystem engines & optional extras** | **Core:** `starlette`, `uvicorn[standard]` (`uvloop` + `httptools`), `pydantic`, `jinja2` (sync `enable_async=False`, `auto_reload=False` in prod), `httpx`, `cryptography`, `argon2-cffi`, `python-dotenv` (`dotenv_values` only), `python-multipart`, `structlog` (per-`App` `wrap_logger`), `click`, `rich`. **Extras:** `[db]` (`sqlalchemy[asyncio]`, `alembic`), `[postgres]` (`psycopg[binary]`), `[sqlite]` (`aiosqlite`), `[redis]` (`redis>=5`), `[storage]` (`obstore`), `[mail]` (`aiosmtplib`), `[bcrypt]`, `[schedule]` (`croniter`), `[i18n]` (`babel`), `[testing]` (`faker`), `[otel]` (`opentelemetry-*`). | Keeps base installs fast and lean while removing redundant `psycopg[pool]` and avoiding global library state. |
| 9 | **What Karu builds custom** | `v0.1.0` core (~15–25k LOC): `App`/`Options`/`Package`/`Registrar`/`UnitScope`/fail-fast boot, pure ASGI `Kernel`/`Router`/`HandleCORS`/`TrustHosts`, stateless `@model.dataclass(kw_only=True, slots=True)` ORM (logical `DatabaseIdentity`, keyword-only `relation: str | None = None`), validation facade, `auth` & runtime `Ability[U]` policies, Inertia v3 + Vite + Head, `cache` (single-flight SWR `flexible()`, bounded LRU `memo()`), `queue`, `storage`, `httpclient`, `process`, `mail`, and 3-tier `karu.testing` fakes & contract suites. `v0.2.0` adds `workflow`, embedded `reverb`, `feature`, `notification`, and database `search`. | Ships a focused, production-hardened core first without compromising the cohesive full-stack vision. |

### Security Architecture Invariants

Every subsystem MUST uphold these invariants (enforced via Ruff `"S"`, unit tests, and code review):

- **No silent secret leaks:** `Encrypted[T]` implements `JsonSecretRefusal` (raises `TypeError` on JSON encode) and redacts `__repr__`/`__str__`. `Hidden[T]` / `model.hidden()` enforces omission on `User.password` and `remember_token`. Config secrets use `SecretStr`. Default `structlog` processor scrubs secret keys and wrapper types.
- **No XSS in embedded JSON:** All `<script>`-embedded JSON (Inertia `<script data-page>`, JSON-LD, inline bootstrap data) MUST use `html_safe_json_dumps()` escaping `<`, `>`, `&`, `\u2028`, `\u2029`; preserve `guard_head`.
- **Fail-closed authorization:** Policies MUST return explicit `Decision | bool`; returning `None` raises `TypeError` (never allow). `Ability[U]` / `GuestAbility[U]` are runtime callable wrapper classes carrying `user_type` + `allow_guest`.
- **Bounded password hashing:** `argon2-cffi` executes on a **dedicated bounded `ThreadPoolExecutor`** (`HASH_MAX_CONCURRENCY`), never inline on the event loop or via unbounded `asyncio.to_thread()`. Cap password input at `1024` bytes; `attempt_throttled()` checks and increments the throttle key *before* calling `attempt()`, which runs constant-time dummy verification (`dummy_check()`) when the user is not found.
- **Domain-separated modern crypto:** Derive HKDF-SHA256 subkeys (`"crypt"`, `"cookie"`, `"signed-url"`) from `[APP_KEY, *APP_PREVIOUS_KEYS]`. AES-256-GCM cookies bind cookie name as AAD (`b"karu:cookie:" + name`). Zero SHA-1 anywhere in cookies or email verification.
- **Safe CORS, proxies, redirects & signatures:** `HandleCORS.validate()` fails fast at boot if `allow_credentials=True` and (`"*"` in `allowed_origins` or both `allowed_origins` and `allowed_origin_patterns` are empty). `python main.py serve` passes `proxy_headers=False` to Uvicorn. `redirect_intended()` and `web.back()` share strict `is_safe_redirect()`. `urls.verify()` operates on raw ASGI `raw_path`/`query_string` bytes and rejects missing/duplicate `signature` or duplicate `expires`. Cookie session size limit (`4096` B) checks the final encrypted `Set-Cookie` header.
- **Storage, serialization & runtime hardening:** Local disk ops use symlink-safe `dir_fd` + `O_NOFOLLOW` (or verified `obstore` `LocalStore`), and `/storage` sets `CSP: sandbox; default-src 'none'` + `X-Content-Type-Options: nosniff`. Queue/workflow/session/cache serialization is strictly JSON-only with startup allowlists (zero `pickle` or dynamic imports). Login throttle keys and DB `remember_token` values are SHA-256 hashed. OAuth2 `pendingLogin` binds `client_id` + `nonce` + TTL with `follow_redirects=False` and HTTPS enforcement. `public/hot` and `INERTIA_DEVTOOLS_*` are gated strictly to `APP_ENV == "local"`. Reverb defaults to `127.0.0.1` + `APP_URL` origin, bounded outbox dropping slow consumers, fail-fast on `workers > 1` without Redis pub/sub scaling, and rejects `:` in `socket_id`/`channel_name`.

### Dialect Capability Matrix (Phase 2a+)

| Capability | SQLite (`aiosqlite`) | PostgreSQL (`psycopg`) |
| --- | --- | --- |
| Transactional DDL | Emulated (`isolation_level = None` + `BEGIN` listeners) | Native |
| Table rebuild (`alter`) | Alembic `batch_alter_table` + `PRAGMA defer_foreign_keys = ON` | Native `ALTER TABLE` |
| WAL / Concurrency | Auto WAL + `busy_timeout=5000` on file DBs | MVCC |
| Bulk `IN` optimization | 500-item chunking | `= ANY(:ids)` |
| `RETURNING` / Claim | Supported (3.35+) | Native `UPDATE ... RETURNING *` |
| Concurrent indexes (`online()`) | N/A (raises / documented no-op) | `CREATE INDEX CONCURRENTLY` (`NoTransaction`) |
| Vector / Full-text | FTS5 fallback / limited | `pgvector` + `tsvector` |
| Partial indexes | Supported | Supported (used by DB queue) |

### Python Conventions & Idioms

- **Handlers** receive `request: web.Request` and return `web.Response` (`async def store(request: web.Request) -> web.Response:`).
- **Naming**: `snake_case` functions/methods/modules, `PascalCase` classes/types/dataclasses; predicates prefixed with `is_`, `has_`, `can_`, `should_`.
- **Errors**: Domain/lower-layer code raises typed exceptions (e.g., `NotFoundError`, `UniqueViolationError`, `ValidationError`, or custom subclasses declaring `status_code: int`). Handlers may either raise or return `web.fail(err)` / `web.abort(status)`.
- **Time**: Always read current time via `dates.now()` (backed by the scope's `Clock`) so tests can deterministically use `client.travel(...)`.
- **Modular file size**: Keep modules focused and under ~600 lines, split cleanly by responsibility.
- **No `middleware/` app directory shadowing**: Application-specific middleware lives beside its feature module (e.g., `billing/middleware.py`).
- **One-way dependency flow**: `bootstrap` → `handlers`, `jobs`, `commands` → `actions` → `services` → integration packages (`billing`, `geo`, `search`).

---

## 3. Complete Subsystem Mapping (reference framework → `karu`)

Every package and subpackage in the reference framework maps cleanly to a module under `karu` with its hybrid underlying engine explicitly identified.

### 3.1 Core Runtime, Configuration, Logging & Tracing

| Go Package | Karu Module | Key APIs & Notes | Underlying Engine |
| --- | --- | --- | --- |
| root (`builtin.go`, `package.go`, `once.go`, `background.go`, `finish.go`, `ticks.go`, `listen.go`, `serve.go`, etc.) | `karu` (`app.py`, `options.py`, `registrar.py`, `package.py`, `once.py`, `background.py`, `finish.py`, `ticks.py`, `runner.py`) | `App` (ASGI 3.0 callable), `Options`, `Routes`, `MiddlewareStacks` (incl. `reverb`), `Package` protocol, `Registrar` (incl. `packages()`), `builder()`, `once()` / `once_for()`, `background()`, `on_finish()` / `on_finish_for()`, `Tick`, `run()`, `services_of()` | Custom (stdlib `asyncio`, `contextvars`) |
| `internal/scope` (+ `internal/*` helpers) | `karu._internal.scope` (+ `dot`, `callsite`, `refusal`, `reload`, `telemetry`, `terminal`, `version`, `views`, `authguard`, `inertiadevtools`, `schemadump`, `querylog`, `querycheck`, `routepattern`, `dbrule`, `socialdrivers`, `reverb`, `modelstate`, `dbpool`, `disposition`, `hostpattern`, `queryarg`) | `ContextVar`-backed `AppScope` / `RequestScope`, `Clock`, `Unit` (per-request `once` memoization & finish callbacks) | Custom (stdlib `contextvars`) |
| `config` | `karu.config` | `Config` dataclasses (`App`, `Server`, `Database`, `Cache`, `Session`, `Queue`, `Redis`, `Mail`, `Filesystems`, `Broadcasting`, `Inertia`, `Search`, `Features`, `Workflow`, `Hashing`, `Log`, `Tracing`, `CORS`), `Env` with typed getters collecting all parse errors at boot (`string()`/`int()`/`bool()` default to `""`/`0`/`False` when fallback omitted), `SERVER_BODY_TIMEOUT` (60s idle body limit), `DB_STICKY` (default `True`), `TRUSTED_PROXIES="*"` (immediate peer only), `read_env()`, `read_testing_env()`, `root()` | `python-dotenv` + Pydantic / dataclasses |
| `log` | `karu.log` | Structured logging with context-bound attrs (`with_`, `without`, `value`, `attrs`), hidden job-propagated attrs (`with_hidden`, `hidden`, `without_hidden`), channels (`stderr`, `daily`, custom `LogHandler`), request ID injection | **`structlog`** (native `contextvars`) |
| `tracing` | `karu.tracing` | `start(name, **attrs)` async context manager, OTLP exporter, option to ignore incoming HTTP trace headers, automatic spans for HTTP, DB, Queue, Workflow, HTTP client | optional `[otel]` (`opentelemetry-*`) |

### 3.2 HTTP Kernel, Routing, Middleware, URLs, Cookies & Sessions

| Go Package | Karu Module | Key APIs & Notes | Underlying Engine |
| --- | --- | --- | --- |
| `web` (incl. `web/renderer`) | `karu.web` | ASGI 3.0 `Kernel`, `Request` (`path_value`, `path_int`, `full_url`, `root`, `host`, `hostname`, `is_secure`, `ip`, `ip_network` for IPv4 / IPv6 `/64`, `is_`, `full_url_with_query`, `bearer_token`, `accepts`, `prefers`, `expects_json`, `is_precognitive`, `validate`, `validate_query`, `query`, `file`, `session`, `user`, `after_response`, `background`, `report`), bounded JSON/multipart/form/old-input limits, `Response` builders (`text`, `html`, `json`, `created`, `no_content`, `redirect`, `redirect_route`, `back` ignoring cross-origin/unsafe `Referer`, `view`, `file`, `download`, `disk_file`, `disk_download`, `stream`, `json_stream`, `event_stream` SSE, `with_body`, `fail`, `abort`), `Errors` customization, debug HTML error renderer | **Starlette** ASGI primitives + `python-multipart` + `uvicorn` / `granian` |
| `routing` | `karu.routing` | `Router`, HTTP verb methods (`get`, `post`, `put`, `patch`, `delete`, `options`, `any`, `match`), `redirect`, `view`, `inertia`, `group` (prefix, middleware, name prefix, domain, head metadata, `precognitive()`), `resource` / `singleton` (nested, per-action middleware), `fallback` (`GET`/`HEAD`-only), named route helpers accepting model params in any order / single-param shorthand, parameter constraints, route limits & timeouts, broadcast `Channels` (`private`/`presence` typed to `user: U` auto-rejecting guests with `403`) | Custom facade over **Starlette** routing/WS |
| `middleware` | `karu.middleware` | `Middleware` protocol (`async def handle(request, next)`), `middleware_func`, default stacks (`Global`, `Web`, `API`, `Reverb`): `TrustHosts`, `HandleCORS`, `SecurityHeaders`, `SpoofMethods`, `TrimStrings` & `ConvertEmptyStrings` (also transform JSON bodies, wildcard `except` paths), `EncryptCookies`, `StartSession`, `ValidateCSRFToken` (`403` + `CSRFTokenMismatchError` + `X-CSRF-Error: token-mismatch`), `PreventStaleDatabaseReads`, `CacheHeaders`, `ValidateSignature`, `Throttle`, `RequireFeature` *(no maintenance-mode middleware)* | Custom + **Starlette** CORS / TrustedHost / StaticFiles |
| `urls` | `karu.urls` | `Generator`, `to()`, `route()`, `has()`, `signed_route()`, `temporary_signed_route()`, `temporary_signed_url()`, `verify()` | stdlib (`hmac`) |
| `cookie` | `karu.cookie` | `new()`, `session()`, `forever()`, `forget()`, `encrypt()`, `decrypt()` | stdlib + `karu.crypt` |
| `session` | `karu.session` | `Session` (incl. `value_or(key, default)`), `Store` protocol, `MemoryStore`, `FileStore`, `DatabaseStore` (`create_table()`, separate `sessions` migration with unsigned `user_id`), Redis store (via `karu.redis`), ID generation/validation, garbage collection, flash data, user session invalidation | Custom over DB / Redis / file |

### 3.3 Security, Cryptography, Hashing, Authentication & Authorization

| Go Package | Karu Module | Key APIs & Notes | Underlying Engine |
| --- | --- | --- | --- |
| `crypt` | `karu.crypt` | `Encrypter` (AES-256-GCM authenticated encryption, key rotation via `APP_PREVIOUS_KEYS`), `generate_key()`, `encrypt_string()` / `decrypt_string()`, `encrypt()` / `decrypt()`, `Encrypted[T]` model column type | **`cryptography`** |
| `hash` | `karu.hash` | `Hasher` (`argon2id` default, `bcrypt` compat), `make()`, `check()`, `needs_rehash()`, `PasswordRule` | **`argon2-cffi`** |
| `auth` (incl. `auth/social`) | `karu.auth` & `karu.auth.social` | `Authenticatable` & `MustVerifyEmail` protocols (explicit methods, no field-name reflection), `SessionGuard[U]` middleware (`remember_for`), composable `auth.via()` request guards (`.or_()`, `.or_session()`, `.optional()`), `Users[U]` protocol (incl. `find_by_email()`) & `ModelUsers[U]`, `user()`, `check()`, `id()`, `with_user()`, `attempt()`, `attempt_throttled()` (login + IPv4 / IPv6 `/64` network, counted before password check), `via_remember()`, `validate()`, `login()`, `logout()`, `logout_current_device()`, `logout_other_devices()`, `check_password()`, `update_password()`, `Authenticate`, `RedirectIfAuthenticated`, `RequireVerifiedEmail`, `redirect_intended()`, password resets, email verification, auth events (`LoggedIn`, `LoginThrottled`, `PasswordReset`, etc.), typed policies (`Ability[U]`, `GuestAbility[U]`, `authorize()`, `allow()`, `deny()`, `deny_as_not_found()`, `deny_with_status()`), `auth.social` OAuth2 (`google`, `github`, `microsoft` + custom providers + dynamic per-login credentials via `redirect_with` / `user_with`) | Custom + `httpx` (OAuth2) |

### 3.4 Database, Schema, Migrations, ORM, Pagination, Factories, Seeding & Search

| Go Package | Karu Module | Key APIs & Notes | Underlying Engine |
| --- | --- | --- | --- |
| `db` (incl. `postgres`, `sqlite`) | `karu.db` (+ `postgres`, `sqlite`) | Async pool, `Driver` & `Dialect` protocols, dynamic DB password callback (`cfg.database.password`, e.g., RDS IAM), idle connection ping (>1s), automatic single retry on lost connections outside transactions, read/write replica routing + sticky writes (default `True`), `writer()` scope helper, nested transactions via savepoints, `in_transaction()`, `observe_transaction()` / `DB.observe()` (`TransactionObserver`), immutable `Query` builder (`table`, `select`, `where*`, `or_where*`, `where_contains`, `where_contains_if`, `where_eq_if`, `where_in`, `where_null`, `where_between`, `where_exists`, `where_json`, `where_date`, full-text, vector similarity, joins, unions, `order_by`, `latest`/`oldest` defaulting to `created_at`, `group_by`, `limit`, `without_limit`, `offset`, `when`, `lock_for_update`, `insert`, `upsert`, `update`, `delete`, `chunk`, `cursor`, aggregates), raw `exec`/`select`/`select_one`/`cursor`, `JSON[T]` (accepts plain values & `Sometimes[T]`), `Vector`, `QueryListener`, typed DB errors (`NotFoundError`, `MultipleRowsError`, `UniqueViolationError`) | **SQLAlchemy Core** (async engine/dialects/compiler — *no ORM*) + optional `[postgres]` (`psycopg`), `[sqlite]` (`aiosqlite`) |
| `schema` | `karu.schema` | `Blueprint`, `create()`, `alter()`, `rename()`, `drop()`, `drop_if_exists()`, `drop_all_tables()`, column types/modifiers/defaults/generated/vector columns (`timestamp_tz`, `timestamps_tz`, `soft_deletes_tz`), indexes (incl. PostgreSQL `online()` concurrent builds), foreign keys, check constraints, SQLite table-rebuild emulation, schema introspection, `ensure_vector_extension()`, `without_foreign_key_constraints()`, `schema:dump` | **Alembic Operations (`op` & `batch_alter_table`)** + SQLAlchemy Core Inspector |
| `migrate` (root `migrate.go`) | `karu.migrate` | Forward-only transactional `Migration` runner (`NoTransaction` opt-out), `migrations` table tracking, `migrate`, `migrate:fresh`, `migrate:status`, `make:migration`, schema dump loading on fresh DB, framework table helpers (`cache`, `feature`, `queue`, `session`, `workflow`) | Custom runner over `karu.db` & `karu.schema` |
| `model` | `karu.model` | Stateless `@dataclass` ORM with optional lightweight `model.Model` value/mixin (weak pool ref + immutable loaded-relations set — no ActiveRecord base class, codegen, or session cache) for `relation_loaded()`, connection-aware `model.is_same()`, and `omitzero`/loaded-`null` JSON semantics. Table/column inference + overrides (`table_name()`), `int` / UUIDv7 / lowercase ULID PKs, `Annotated` metadata for `db` options and relationships (`BelongsTo`, `HasOne`, `HasMany`, `BelongsToMany`, `HasOneOfMany`, `HasOneThrough`, `HasManyThrough`, `MorphTo`, `MorphMany`, `MorphToMany`, pivot models). `query(M)`, `find()`, `from_route()` (infers `{model}`), `create()`, `insert_many()`, `first_or_create()`/`update_or_create()`/`update_or_insert()` (mandatory lookup criteria), `upsert()`, `save()`, `update()`, `delete()`, `refresh()`/`fresh()` (writer reads), `replicate()`, `with_()`, `with_where()`, `with_required()`, `with_required_where()`, `load()`, `load_where()`, `load_many_where()`, `has_where()`, `doesnt_have_where()`, `has_count_where()`, `with_count()`/`with_count_where()`/`with_sum()`/`with_avg()`/`with_min()`/`with_max()`/`with_exists()`, inferred optional trailing relation names (`related`, `create_related`, `where_belongs_to`, `attach`/`attach_missing`/`detach`/`update_join_row`), writer reads on scoped M2M writes & locking eager loads, `sync`/`toggle`, scopes, hooks, model events (`muted()`), `UniqueRule` / `ExistsRule` | Custom stateless mapper over `karu.db` (SQLAlchemy Core) |
| `pagination` | `karu.pagination` | `Paginator[T]`, `SimplePaginator[T]`, `CursorPaginator[T]`, `Cursor`, `ScrollMetadata` (for Inertia infinite scroll) | Custom (stdlib) |
| `factory` | `karu.factory` | `Factory[M]`, `new(M)`, states, sequences, related factories, seeded `Faker`, `unique()` | Custom + optional `faker` |
| `seed` (root `seed.go`) | `karu.seed` | `Seeder` protocol/dataclass, `db:seed` runner, package seeders before app seeders, model-event muting option | Custom over `karu.db` |
| `search` | `karu.search` | `Engine` protocol, `Searchable` models, `query(M, terms)` fluent builder, `database` full-text engine, `pgvector` engine (the app supplies the embedding function), `memory` and `null` engines, sync listener & queued sync (`SEARCH_QUEUE`), `search:*` commands | Custom over `karu.db` |

### 3.5 Validation

| Go Package | Karu Module | Key APIs & Notes | Underlying Engine |
| --- | --- | --- | --- |
| `validation` (incl. `validation/rule`) | `karu.validation` & `karu.validation.rule` | `Sometimes[T]` sentinel (via native `model_fields_set`), **Precognition** (`Precognitive()`, `Precognition-Validate-Only`, `is_precognitive()`), Pydantic model & `@dataclass` form validation, `validate(cls, data)` / `await request.validate(cls)`, inline `rule.field(...)` rules on `await request.validate(cls, ..., bag=)` / `await request.validate_query(cls, ...)` / `validate_request(request, cls, ...)`, nested objects & lists (`contains`, `distinct`), skipping DB `Unique`/`Exists` inside failed nested lists/objects, conditional rules, custom messages & labels, custom sync/async rules (`Unique`, `Exists`, `Password`, `CurrentPassword`, file/image MIME rules), `dont_flash`, error bags & old input flashing | **Pydantic v2 (`pydantic-core`, Rust)** + thin Karu facade |

### 3.6 Frontend, Templates, Vite, Head Metadata & Inertia

| Go Package | Karu Module | Key APIs & Notes | Underlying Engine |
| --- | --- | --- | --- |
| `view` | `karu.view` | Async environment, dot-notation lookup (`posts.show`), package namespaces (`pkg::view`), app overrides (`resources/views/vendor/<ns>/`), `vendor:publish`, `vendor_asset()`, `share()`, custom functions, auto-reload in debug | **`jinja2`** |
| `vite` | `karu.vite` | `Vite`, HMR dev server detection (`public/hot`), production `manifest.json` parsing & caching, `vite()` & `vite_react_refresh()` template helpers, CSP nonce | Custom (stdlib) |
| `head` (incl. `head/jsonld`) | `karu.head` & `karu.head.jsonld` | `Head`, `Config`, `Page`, `ThemeColor`, `Icon`, `Preload`, `Feed`, `Image`, `Link`, `Canonical`, `Paginator`, `apple_touch_icon()`, `rss()`, `atom()`, `canonical_url()`, `paginated()`, `error_page()`, JSON-LD schema helpers | Custom (stdlib) |
| `inertia` | `karu.inertia` | Full Inertia v3 protocol: `Middleware`, `render()`, `render_page()`, `location()`, `flash()`, `share()`, `encrypt_history()`, `clear_history()`, `preserve_fragment()`, `preserve_big_integers()`, `view_data()`, `without_ssr()`, `lazy()`, `always()`, `optional()`, `defer()`, `merge()`, `deep_merge()`, `scroll()`, `once()`, `live()`, `None` prop serialization as `null`, SSR HTTP client (with SSR title deduplication), asset versioning, DevTools recorder (`INERTIA_DEVTOOLS_HOSTS`), error pages | Custom + **`httpx`** (SSR) |

### 3.7 Redis, Caching, Rate Limiting, Storage & Feature Flags

| Go Package | Karu Module | Key APIs & Notes | Underlying Engine |
| --- | --- | --- | --- |
| `redis` | `karu.redis` | Named async Redis `Connections`, `from_()` returning default client, `manager()` for dynamic `add()`/`remove()`, pipelining, Lua scripts, pub/sub, sorted sets, `RedisCacheStore`, `RedisSessionStore` | optional `[redis]` (`redis.asyncio`) |
| `cache` | `karu.cache` | `Store` / `ManyStore` / `PruningStore` protocols, lazy selectors (`use()`, `memo()`, `lock()`, `restore_lock()`, `force_release_lock()`), `MemoryStore`, `FileStore`, `DatabaseStore`, `RedisCacheStore`, `FailoverStore`, `DiscardStore`, `get`/`many`/`pull`/`has`/`put`/`put_many`/`add`/`compare_and_swap`/`touch`/`increment`/`remember`/`flexible` (SWR)/`forget`/`flush`, per-request `memo()`, `AtomicLock` / `LockTimeoutError`, `cache:clear`, `cache:prune` | Custom over memory / file / DB / Redis |
| `rate` | `karu.rate` | `Limit`, `Quota`, `TooManyAttemptsError`, guest/login limits by IPv4 address or IPv6 `/64` network (`request.ip_network()`), `per_second()`, `per_minute()`, `per_hour()`, `per_day()`, `per()`, `attempt()`, `check()`, `hit()`, `clear()` | Custom over `karu.cache` |
| `storage` | `karu.storage` | `Disk`, `File`, `Metadata`, `SignedRequest`, `local` / `public` (mounted as explicit `GET|HEAD|PUT` routes at `/storage`) / `s3` (`connect_timeout` & `timeout`) / `memory` fake drivers, `build()`, `stat()` (replaces `metadata`), `path()` / `disk.path()`, streams, copy/move, temporary signed URLs (signed download filenames & upload content types) | **`obstore`** (Rust, optional `[storage]`) + local stdlib |
| `feature` | `karu.feature` | `Scope`, `Global`, `Flag[S, V]`, `define()`, `active()`, `value()`, `activate()`, `deactivate()`, `forget()`, `all()`, `load()`, `for_everyone()`, `MemoryStore`, `DatabaseStore`, `RequireFeature` middleware, `feature:purge` | Custom over `karu.db` / `karu.lottery` |

### 3.8 Events, Queues, Workflows, Scheduling, Tasks, Broadcasting, HTTP Client & Process

| Go Package | Karu Module | Key APIs & Notes | Underlying Engine |
| --- | --- | --- | --- |
| `event` | `karu.event` | `Dispatcher`, `listen(EventT)`, `listen_at_dispatch(EventT)`, `has_listeners(EventT)`, sync & queued listeners, `dispatch()`, `muted()`, after-commit transaction awareness | Custom (stdlib) |
| `queue` (incl. `redisqueue`) | `karu.queue` (+ `redis`) | `Queue`, `Driver` / `BulkPusher` / `Sizer` / `Failer` protocols, `sync`, `database`, `redis`, `discard` (pluggable custom drivers e.g. `saq`/`procrastinate`), unique jobs (`unique=True`, `unique_id()`, `unique_for`), job serialization (incl. model references), `dispatch()`/`dispatch_sync()`/`bulk()`, retries/backoff/timeouts, debouncing, job middleware, `Chain`, `Batch`, failed jobs table, `JobProcessed.err`, worker with concurrency & graceful shutdown, `queue:*` commands (`queue:clear` production confirmation), `make:job` | Custom thin async core over DB / Redis |
| `workflow` | `karu.workflow` | Durable replayable workflows on top of `queue`: `Run`, `runs(filter)` (`RunSummary`), `retry(run_id)`, `cancel()` (lets active step finish), `step()` / `do()`, parallel steps, `sleep()`, `wait()` / `resume()`, typed tokens (`claim_token()`), resume URLs, `Inbox[T]`, `tries`/`backoff`/`timeout`/`fatal()`, `start()`, `MemoryStore`, `DatabaseStore` (3 tables), lifecycle events, CLI commands | Custom over `karu.queue` & `karu.db` |
| `schedule` | `karu.schedule` | `Schedule`, `Task`, cron parser, fluent intervals, overlap locks, events, `schedule:run`, `schedule:work`, `schedule:list` | Custom + cron parser (`croniter` optional) |
| `task` | `karu.task` | Structured concurrency propagating `ContextVar` scope: `run()`, `both()`, `Group`, `map(items, concurrency, fn)`, `each()`, `first()`, `timeout()`, `sleep()`, `go()`, plus server `Tick` / `TickRunner` | stdlib **`asyncio.TaskGroup`** |
| `broadcast` (+ `reverb.go`, `internal/reverb`) | `karu.broadcast` & `karu.reverb` | `Channel` (`public`, `private`, `presence`), `Event`, `Broadcaster`, `reverb`/`log`/`discard` connections, `/broadcasting/auth`, `to_others()`, queued & immediate send, built-in local ASGI WebSocket server (`reverb:start` with `MiddlewareStacks.reverb` & untrusted `channel_data` hardening) | Custom over **Starlette WS** |
| `httpclient` | `karu.httpclient` | Fluent immutable `Client`: `get`/`post`/`put`/`patch`/`delete`, `*_json`, `stream`, `base_url`, `url_parameters`, `token`, `basic_auth`, `form`, `multipart`, `attach`, retries/timeouts, `ensure_successful()`, typed errors | **`httpx.AsyncClient`** (+ `MockTransport` for `HttpFake`) |
| `process` | `karu.process` | Async subprocess wrapper: `run()`, `shell()`, `start()`, `start_shell()`, `dir`, `timeout`, `idle_timeout`, `env`, `input`, `stdout`, `stderr`, `quietly`, `ensure_successful()`, `Result`, typed errors | stdlib `asyncio.create_subprocess_*` |

### 3.9 Communication

| Go Package | Karu Module | Key APIs & Notes | Underlying Engine |
| --- | --- | --- | --- |
| `mail` | `karu.mail` | `Mailable`, `Email`, `Message`, `Address`, `Attachment`, `Transport` protocol, `log`, `smtp`, Jinja2 mail views, `to()`/`send()`/`queue()`/`render()` | optional `[mail]` (`aiosmtplib`) |
| `notification` | `karu.notification` | `Notification`, `NotificationChannel`, `ShouldQueue`, `send()`, `send_now()`; `mail`, `database`, and `broadcast` channels, plus custom channels an app registers | Custom over `mail`, `broadcast`, `db`, `queue` |

### 3.10 Utilities

| Go Package | Karu Module | Key APIs & Notes | Underlying Engine |
| --- | --- | --- | --- |
| `strings` | `karu.strings` | Case conversions, `plural`/`singular`, `slug`, `uuid`, `uuid7`, lowercase `ulid` default, `password`, `squish`, masking, truncation | stdlib (optional `inflect`) |
| `dates` | `karu.dates` | Clock-aware `now()`, calendar `Date`, helpers (`is_past`, `is_today`, `start_of_day`, `add_months`, `diff_in_days`, etc.) | stdlib `datetime` |
| `number` | `karu.number` | `format`, `currency`, `cents`, `file_size`, `abbreviate`, `percentage`, `ordinal` | stdlib |
| `numeric` | `karu.numeric` | `Decimal` helpers (`parse`, `from_int`, exact DB/JSON serialization) | stdlib `decimal` |
| `lottery` | `karu.lottery` | `Lottery`, `odds()`, `always_win()`, `always_lose()`, `fix()` | stdlib |
| `inspiring` | `karu.inspiring` | Sample quotes utility used by starter `inspire` command | stdlib |

### 3.11 Console & Testing Fakes

| Go Package | Karu Module | Key APIs & Notes | Underlying Engine |
| --- | --- | --- | --- |
| `console` | `karu.console` | `Console`, `Command` protocol, `Argument`, flag/option parsing, isolatable commands (`--isolated[=code]`, `Isolation`), styled output, interactive prompts/menus/`c.search()` dynamic prompt/`c.confirm_to_proceed()`/validation, progress bars & spinners, shutdown signals, all built-in commands (`help`, `list`, `serve`, `reverb:start`, `route:list`, `event:list`, `key:generate`, `cache:*`, `migrate*`, `schema:dump`, `db:seed`, `make:*`, `vendor:publish`, `feature:purge`, `search:*`, `queue:*`, `schedule:*`, `workflow:*`) | **`click`** + **`rich`** |
| test client | `karu.testing` | `TestClient`, `env()`, `config()`, `get_route()`, `find()`, `refresh()`, `refresh_database`, `seed_once`, `fake_disk()`, `queue()`, `lottery()`, `travel()`, `with_precognition()`, `command()` (`answer()`, `answer_search()`, `signal()`), `context()` | Custom + **`httpx.ASGITransport`** |
| `webtest` | `karu.testing.web` | Fluent HTTP `Response` assertions (status, redirect, header, download, content, `assert_see_text()` / `assert_dont_see_text()` / `assert_see_text_in_order()`, validation, `assert_successful_precognition()`, JSON path, Inertia props incl. `count()`, view, head metadata), `fake_file()`, `fake_image()` | Custom |
| `broadcasttest`, `eventtest`, `httpclienttest`, `mailtest`, `notificationtest`, `processtest`, `queuetest`, `workflowtest` | `karu.testing.<name>` | Dedicated first-class fakes (`BroadcastFake`, `EventFake`, `HttpFake`, `MailFake`, `NotificationFake`, `ProcessFake`, `QueueFake` incl. `assert_batched_job`, `assert_batched_job_times`, `batched_jobs`, `WorkflowFake`) | Custom (`httpx.MockTransport` for `HttpFake`) |

---

## 4. Remaining Work

Six steps, in order, each one its own pull request. Each step ends with its fakes, contract suites, bundled guides, both copies of `.agents/skills/`, and `CHANGELOG.md` updated, and with every check in CI passing.

### Step 1: Remove the outside-service integrations *(Done)*

First, because it makes every later step smaller, and because everything here except Resend is unreleased, so removing it now breaks no published version.

- Delete `karu.sms`, `karu.slack`, `queue/sqs.py`, `mail/ses.py`, the Resend transport, and the Meilisearch, Typesense, and Turbopuffer search engines with their shared HTTP code.
- Delete what exists only for them: their `Options` and `Registrar` hooks, `app.sms` and `app.slack`, settings and environment variables, boot checks, the `sms` and `slack` notification channels, the Slack job, the fakes, contracts, tests, and the AWS request signing code.
- Keep the `Transport`, queue `Driver`, `SearchEngine`, and `NotificationChannel` protocols, so an app can still add its own service.
- Remove them from the README, the bundled guides, `.env.example`, and the unreleased `0.2.0` changelog entry. Record Resend, which shipped in `0.1.0`, as a breaking removal.

**Done when:** none of those names is left in the framework code, guides, or templates, and choosing a removed driver (such as `QUEUE_DRIVER=sqs`) stops startup with the usual "unsupported" error.

### Step 2: Change a feature flag for everyone *(Done)*

A rollout can set a flag for one user at a time today, but not finish for all of them.

- Add `feature.for_everyone()` with `activate(name, value=True)`, `deactivate(name)`, and `forget(name)`.
- The first two change only values that are already stored; a scope that was never checked still runs the flag's function. `forget` deletes every stored value of that flag.
- Add an `update_all` operation to the feature store protocol, the memory and database stores, and `FeatureFake`. Clear the flag's remembered values in the current unit of work, including when a transaction rolls back.

`activate` already takes a value, so the reference's separate `activate_with` is not needed.

**Done when:** the store contract covers all three on memory, SQLite, and PostgreSQL.

### Step 3: Debounced jobs *(Done)*

Unique jobs keep the first dispatch. Nothing keeps the latest one, which is what "reindex after the last edit" needs.

- Add `debounce_for` and `max_wait` job options and an optional `debounce_id()` method. Without the method, every dispatch of that job type shares one group.
- Each dispatch is delayed by `debounce_for`, and the worker drops it if a newer one is pending. Once the oldest pending dispatch reaches `max_wait`, the next one runs immediately.
- Keep the state in the cache, and refuse a memory-only cache on a shared queue, as unique jobs already do. The `sync` queue runs each job at once.
- Refuse a job that is both unique and debounced. Decide and test what happens in chains and batches.

**Done when:** tests with a controlled clock cover a burst of dispatches, separate groups, `max_wait`, a retry of the surviving job, and two workers, on the memory, database, and Redis queues.

### Step 4: Finish workflows *(Done)*

- **Resume links:** a signed link that delivers a fixed value to a waiting run, for an "Approve" button in an email. It builds on the existing claim tokens. `GET` shows a confirmation page and only `POST` resumes the run, because mail scanners and link previews open links before a person does. A bad or expired signature gets `403`, and a finished or unknown run gets `404`. The app adds the route explicitly.
- **Events:** `RunCompleted`, `RunFailed`, and `RunCancelled`, sent once each time a run ends, whether it ended in a worker or through `cancel()`.
- **`workflow:recover`:** queue a wake-up again for every run that lost its queue job, which happens when a worker dies between saving a run and queuing its wake-up, or when a queue is cleared. That covers runs whose sleep, timeout, or signal is due, runs that never left `pending`, runs whose worker died, and parents whose child has finished. Today such a run waits until someone retries it by hand.
- **`workflow:prune`:** delete finished runs older than 24 hours, or `--hours`, with their history and signals. Keep a child whose parent is still active: the parent reads the child's result from the child's own row each time it replays, so deleting that row would fail the parent.

**Done when:** the store contract covers recovery and pruning on memory, SQLite, and PostgreSQL, running `workflow:recover` twice does not run a step twice, a parent survives pruning after its child finishes, and a test follows a resume link from a sent email to a completed run.

### Step 5: Close the test gaps *(Done)*

These were the open items in [`audit/test-suite-audit.md`](audit/test-suite-audit.md).

- Cover the error paths of social login: failed token exchange, bad state, and provider errors.
- Rewrite the tests that change private attributes to use public APIs or fakes where one exists.
- Bring `audit/codebase-gaps.md` in line with this scope.

**Done when:** no unchecked item is left in the audit files.

### Step 6: Release `0.2.0`

- Check that the README, guides, and changelog match what is on `main`.
- Do a dry run of the release workflow, then publish. Publishing to PyPI can't be undone, so it waits for the maintainer's go-ahead.

**Done when:** `uvx karu new` with the published version creates an app that starts and passes its own tests.

---

## 5. Completed Phases

What each phase delivered. Work that is left is in [Remaining work](#4-remaining-work).

- **`v0.1.0`:** Phases 0, 0.5, 1, 2a, 2b, 3, 4, 5a, 8, the storage, HTTP client, process, and mail parts of Phase 6, and the broadcasting and tracing parts of Phase 7.
- **`v0.2.0` (on `main`, not released):** workflows, notifications, live props, feature flags, and search.

### Phase 0 — Workspace Skeleton, Tooling & CI Foundation *(Complete)*
- **Deliverables**:
  - `uv` workspace `pyproject.toml` covering `packages/karu` and `starter/`, `LICENSE`, `AGENTS.md`, `README.md`, `.github/workflows/ci.yml` (Python 3.12 / 3.13 / 3.14, SHA-pinned Actions, `uv sync --frozen --dev`, `pip-audit`).
  - Configured `ruff` (incl. `"S"`), `ty`, `pytest` (strict function loop scopes, `filterwarnings = ["error"]`, `pytest-randomly`, `pytest-timeout`, `pytest-cov`, `pytest-xdist`).
- **Exit criteria**: `uv sync --dev`, `uv run karu --version`, `uv run ruff check .`, `uv run ruff format --check .`, `uv run ty check packages/karu/src tests starter`, and `uv run pytest` pass with zero warnings.

### Phase 0.5 — Runtime Contracts, Internal Protocols & Typing Smoke Test *(Complete — `v0.1.0`)*
- **Deliverables**: `karu._internal` protocol layer preventing sibling import cycles (`errors`, `protocols` incl. `RouteKeyable` / `TelemetryTracer` no-op seams / `TransactionScopeProtocol` / `JsonSecretRefusal`, `scope` with `UnitScope` / `_tx_scope` / COW `_log_attrs` / `OnceStore` / `Finisher` / `after_commit` / `without_transaction`, `json` with `Sometimes[T]` / `SecretStr` / `html_safe_json_dumps()`, `hostpattern`, `routepattern` boot conflict matrix), plus `ty` PEP 695 generic typing smoke tests.
- **Exit criteria**: Unit tests verify `Once` single-flight & mutual-cycle detection, `Finisher` ordering/replacement/re-register/post-close/`_tx_scope`-clearing, COW `TaskGroup` log-attr isolation, XSS escaping, `SecretStr` refusal, and route conflict matrix.

### Phase 1 — Core Runtime, Config, Pure ASGI Kernel, Router, Middleware, CLI & 3-Tier Testing *(Complete — `v0.1.0`)*
- **Packages**: `karu.dates`, `karu.strings` (lowercase ULID / UUIDv7 via `dates.now()` + `secrets`), `karu.config` (`dotenv_values` only, `SecretStr`, `SERVER_BODY_TIMEOUT`, `DB_STICKY=True`, `TRUSTED_PROXIES="*"` peer-only), `karu.log` (per-`App` `structlog.wrap_logger`, secret scrubber), `karu.crypt` (HKDF-SHA256 + AES-256-GCM + fail-closed `Encrypted[T]`/`Hidden[T]`), `karu.cookie` (cookie-name AAD, zero SHA-1), `karu.urls` (raw ASGI path/query verification, reject duplicate `signature`/`expires`), `karu.web` (pure ASGI `Kernel` + `lifespan`, single streaming `BoundedReceive` for `Limits.body`/`Limits.uploads`/`408`/64 KiB peek+replay, `ip_network`, `after_response`, safe `back()`, SSE with `aclosing` + `http.disconnect`), `karu.routing` (custom `Router`, `GET`/`HEAD`-only `fallback`, `RouteKeyable` named routes), `karu.middleware` (`TrustHosts`, custom `HandleCORS` with boot fail-fast validation, `SecurityHeaders`, `SpoofMethods`, lazy `TrimStrings`/`ConvertEmptyStrings` on form & JSON bodies with wildcard `except`, `CacheHeaders`, `ValidateSignature`), root `karu` (`App`, `Options`, `Registrar` + `packages()` + runtime `builder()`, `Package`, `once`/`once_for`, `on_finish`/`on_finish_for`, `background`, `services_of`, `StartupError`), `karu.console` (`help`, `list`, `serve` with `proxy_headers=False`, `route:list`, `key:generate`, `c.search`, `confirm_to_proceed` — `--isolated` deferred to Phase 3, `MiddlewareStacks.reverb` deferred to Phase 7), 3-tier `karu.testing` + `karu.testing.web` (`httpx.ASGITransport` with explicit `async with app:`, direct ASGI harness, real `uvicorn --port 0` socket test), incremental `starter/` app, and hot-path benchmark.
- **Exit criteria**: All 3 HTTP testing tiers, `asyncio.gather` multi-app isolation test, `starter/` tests, CLI checks, and benchmark pass cleanly; zero Starlette global/middleware leaks.

### Phase 2a — Database Engine, Schema Builder, Forward-Only Migrations & Minimal Events *(Complete — `v0.1.0`)*
- **Packages**: `karu.db` (SQLAlchemy Core async engine, `sqlite` with `isolation_level = None` + `BEGIN` listeners + WAL + `busy_timeout=5000`, `postgres` in CI container, flyweight table registry, `async_creator` dynamic DB password callback, custom `>1s` idle checkout ping with `pool_pre_ping=False`, auto-retry once on acquire/reads outside tx — never ambiguous writes, immutable `Query` builder, `conn.stream()` cursor, `= ANY(:ids)` / 500-item chunking, nested savepoints, `in_transaction()`, `observe_transaction()`, `writer()`, read/write replicas + sticky writes, `JSON`, `Vector`, `QueryListener`), `karu.schema` (local Alembic `Operations(MigrationContext.configure(sync_conn))` inside `run_sync`, `Blueprint`, `PRAGMA defer_foreign_keys = ON`, introspection, `schema:dump`), `karu.migrate` (`migrate`, `migrate:fresh`, `migrate:status`, `make:migration`), `karu.number`, `karu.numeric`, minimal sync `karu.event` (`dispatch`/`listen`/`muted`), and `karu.testing.contracts` DB suite.
- **Exit criteria**: Schema, migration, SQLite batch rebuild, replica/sticky-write, transaction observer, and read-retry contract suites pass on SQLite and PostgreSQL CI container.

### Phase 2b — Stateless `@model.dataclass` ORM, Pagination, Factories, Seeding & `RefreshDatabase` *(Complete — `v0.1.0`)*
- **Packages**: `karu.model` (`@model.dataclass(kw_only=True, slots=True)`, lightweight `model.Model` with logical `DatabaseIdentity`, keyword-only `relation: str | None = None`, int/UUIDv7/lowercase ULID PKs, all relationships incl. polymorphic & pivot models, `_where` / `with_required`, static CRUD fast paths, writer reads on `fresh`/`refresh`/scoped M2M writes/locking eager loads, mandatory lookup criteria, aggregates, hooks, events, `RouteKeyable` binding), `karu.pagination`, `karu.factory` (optional `faker`), `karu.seed` (`db:seed`), `karu.testing` (`RefreshDatabase` with `as_committed`, `statement_savepoints`, replica stripping + separate replica integration tests without `RefreshDatabase`).
- **Exit criteria**: Full CRUD, relationship, pagination, factory, seeder, and `RefreshDatabase` suites pass identically on SQLite and PostgreSQL.

### Phase 3 — Validation, Sessions, Cache, Redis, Auth & Authorization *(Complete — `v0.1.0`)*
- **Packages**: `karu.validation` + `karu.validation.rule` (two-phase Pydantic v2 facade, `Sometimes[T]`, `Precognitive()`, lazy `TrimStrings` raw-bytes fast path, `model.UniqueRule`/`ExistsRule` skipped in failed containers, file/image MIME rules, error bags, old input flashing), `karu.session` (`memory`, `file`, `database` with separate `sessions` migration & unsigned `user_id`, `redis`, `StartSession`, `ValidateCSRFToken` `403` + `X-CSRF-Error: token-mismatch`, `EncryptCookies`, final 4096B cookie check), `karu.cache` (single-key envelope + single-flight SWR `flexible()`, bounded LRU `memo()`, Redis CI container, `cache:clear`/`cache:prune`), `karu.redis`, `karu.rate` (`Throttle`, IPv4 / IPv6 `/64`), `karu.console` `--isolated`/`Isolation`, `karu.hash` (dedicated bounded `ThreadPoolExecutor` for `argon2-cffi`, 1024B password cap, dummy check inside `attempt()` after `attempt_throttled()` throttle check), `karu.auth` (`Authenticatable`/`MustVerifyEmail`, `SessionGuard[U]`, `auth.via()`, hashed login throttle keys & `sha256(remember_token)`, fail-closed runtime `Ability[U]`/`GuestAbility[U]` policies, auth emails decoupled via callbacks/fakes until Phase 6, `auth.social` OAuth2 with `pendingLogin` binding + `follow_redirects=False` + HTTPS).
- **Exit criteria**: Authenticated CRUD, Precognition, session rotation, `403` CSRF, IPv6 `/64` throttling, password reset, email verification, OAuth2 callback, and policy fail-closed tests pass (incl. Redis CI container).

### Phase 4 — Views, Vite, Head Metadata, Inertia v3 & Full Starter App *(Complete — `v0.1.0`)*
- **Packages**: `karu.view` (sync Jinja2 `enable_async=False`, `auto_reload=False` in prod, namespaces + overrides + `vendor:publish`), `karu.vite` (`public/hot` gated to `APP_ENV == "local"`, manifest + CSP nonce), `karu.head` (+ `jsonld`, `html_safe_json_dumps()`, `guard_head`), `karu.inertia` (Inertia v3 protocol with `live()` following in Phase 7, `None` → `null`, flash, history encryption, SSR with title dedupe, DevTools gated to `APP_ENV == "local"`, error pages, `assert_inertia`).
- **Starter app (`starter/`)**: Complete React + TypeScript + Tailwind + Inertia v3 + Vite skeleton mirroring the reference starter, plus `karu new <app>` verified from a built wheel outside the repo.
- **Exit criteria**: Starter app boots via `python main.py serve` + Vite, passes Playwright browser QA, and `karu new` succeeds from the built wheel.

### Phase 5 — Events, Tasks, Queues, Scheduler *(Complete — `v0.1.0`: 5a)* & Durable Workflows *(On `main` for `v0.2.0`: 5b)*
- **Phase 5a (`v0.1.0`)**: Full `karu.event` (queued listeners, `event:list`, `EventFake`), `karu.task` (`asyncio.TaskGroup`, `Tick` / `TickRunner`), `karu.queue` (JSON-only + startup allowlists, `sync`, `database` with Postgres partial indexes & adaptive backoff, `redis`, `discard`, unique jobs with bounded default TTL, chains/batches, failed jobs, `queue:*`, `QueueFake`), `karu.schedule` (`croniter`, overlap locks, `schedule:*`).
- **Phase 5b (`v0.2.0`)**: `karu.workflow` (CTE `Record()`, `UPDATE ... RETURNING *` `Claim()`, lazy replay JSON decode, `memory`/`database` stores, `WorkflowFake`).
- **Exit criteria**: Queue worker retries/uniqueness/batches/graceful shutdown pass on SQLite, Postgres, and Redis; durable workflows (5b) survive simulated restarts identically on `memory` and `database`.

### Phase 6 — Storage, HTTP Client, Process, Mail *(Complete — `v0.1.0` core)* & Notifications *(On `main` for `v0.2.0`)*
- **Core (`v0.1.0`)**: `karu.storage` (symlink-safe `dir_fd`+`O_NOFOLLOW` local/public disk, `/storage` `CSP: sandbox; default-src 'none'` + `nosniff`, `obstore` S3 tested against **RustFS** — not `moto`, verified `obstore.sign()` headers, `StorageFake`), `karu.httpclient` (`httpx.AsyncClient` + `HttpFake`), `karu.process` (`ProcessFake`), `karu.mail` (`log`/`smtp` via `aiosmtplib` + Mailpit container + `MailFake`).
- **Extension (`v0.2.0`)**: `karu.notification` + fake.
- **Exit criteria**: Real-container integration tests pass against RustFS and Mailpit with matching `karu.testing.contracts` fake parity.

### Phase 7 — Broadcasting (Reverb), Inertia Live Props, Feature Flags, Search & Tracing *(Broadcasting and tracing complete in `v0.1.0`; the rest on `main` for `v0.2.0`)*
- **Packages**: `karu.broadcast` + `karu.reverb` (`MiddlewareStacks.reverb`, defaults `127.0.0.1` + `APP_URL` origin, bounded outbox dropping slow consumers, fail-fast on `workers > 1` without Redis pub/sub, reject `:` in `socket_id`/`channel_name`, untrusted `channel_data` hardening, `BroadcastFake`), `inertia.live()`, `karu.feature`, `karu.search` (`database`/`pgvector`/`memory`), `karu.tracing` (per-`App` OTel `TracerProvider`).
- **Exit criteria**: Live WebSocket broadcast reaches a real browser; search and scoped feature flags pass integration tests.

### Phase 8 — Complete Bundled Docs, Agent Skills, Benchmarks & Release Polish *(Complete — `v0.1.0`)*
- **Deliverables**: Version-matched Markdown documentation bundled inside the wheel (`packages/karu/src/karu/docs/*.md`), starter `.agents/skills/*`, cross-phase hot-path benchmark budgets, wheel-bundled `karu new` verification, full cross-DB CI matrix, `pip-audit`, and release packaging.

---

## 6. Verification & Quality Strategy

- **3-Tier HTTP Testing (from Phase 1):** (1) `httpx.ASGITransport` with explicit `async with app:` lifespan, clock-aware cookie jar, and `wait_background()`; (2) direct ASGI `receive`/`send` harness for streaming/SSE/413/408/disconnects/`lifespan`; (3) real `uvicorn --port 0` TCP socket integration tests (`proxy_headers=False`).
- **Isolation & Contract Tests:** `asyncio.gather` concurrent multi-`App` tests, `pytest-randomly`, strict `filterwarnings = ["error"]`, and reusable `karu.testing.contracts` suites executed against both fakes and real drivers (Postgres, Redis, RustFS, Mailpit).
- **Static & Security Checks:** `ruff check` (incl. `"S"`), `ruff format --check`, `ty check`, and `pip-audit` enforced on every CI run.
- **Hot-Path Benchmarks:** Introduced per phase (`@pytest.mark.benchmark`) tracking ASGI dispatch, routing, JSON validation, ORM hydration, and cache/queue throughput.
- **Browser / E2E Verification:** Starter app verified in a real browser via Playwright (Inertia v3, Vite, CSRF, auth, error pages, Reverb).
- **Architecture Hygiene:** Source files focused and under ~600 lines, zero global singletons, no subsystem shipped without its test fake.
