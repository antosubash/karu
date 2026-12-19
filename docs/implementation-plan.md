# Karu — Architecture & Implementation Plan

> **Reference baseline:** Explored directly from local checkouts of [`laravel/go`](https://github.com/laravel/go) (`/home/anto/Repos/laravel-go`, `v0.4.0` / `0.x` @ `595768d`) and [`laravel/go-framework`](https://github.com/laravel/go-framework) (`/home/anto/Repos/laravel-go-framework`, `v0.4.0` / `0.x` @ `acdf46ef`).

This document defines the architecture, approved hybrid Python stack, complete subsystem mapping, and phased implementation roadmap for **Karu (கரு — *"core, kernel, essence"*)** — a full-stack, async-first Python web framework inspired by Laravel for Go.

---

## 1. Architectural Analysis of Laravel for Go (Reference Baseline)

`laravel-go-framework` contains **126,434 LOC** of non-test Go source across **37 root source files** (9,742 LOC) and **60 subdirectories** (including `internal/` and 12 `*test` packages), built on roughly **19 direct third-party dependencies** (`pgx`, `mysql`, `sqlite`, `go-redis`, `godotenv`, `cors`, `mimetype`, `go-pluralize`, `opentelemetry`, `x/crypto`, `x/net`, `x/sys`, `x/term`, `protobuf`, `go-cmp`).

`laravel-go` is a lean, batteries-included full-stack starter application with React + TypeScript + Tailwind + Inertia v3 + Vite Plus + bundled `.agents/skills/`.

### Five Core Architectural Pillars

1. **Zero global state (`internal/scope`, `scope.go`)**
   - Every unit of work — HTTP request, queued job, console command, scheduled task, workflow step, or test client — runs with an isolated `appScope` (or `requestScope` for HTTP requests).
   - That scope carries the `App` reference, `Config`, controllable `Clock`, `Services`, memoized per-request values (`Once` / `OnceFor`), memoized cache reads (`cache.Memos`), feature flag evaluation cache, request-scoped URL root, and active database transaction / write-tracking state.
   - Because nothing lives in package globals, every test builds an independent `App` via `tests.New(t)` and runs in parallel with isolated routes, config, clock, sessions, and database transactions.

2. **Explicit application wiring (`bootstrap/app.go`, `laravel.Options`)**
   - `bootstrap/app.go` returns a single `Options` struct listing routes, middleware (four stacks: `Global`, `Web`, `API`, and `Reverb` for `reverb:start`), users, views, errors, password rules, head config, logger/log handlers, drivers, query listeners, cache/session stores, DB, migrations, schema dumps, seeders, morphs, searchable models, commands, listeners, features, mailers, Slack actions, jobs, workflows, `Register`, `Services`, queue connections, notification channels, social providers, HTTP client customizer, lottery, ticks, schedule, and tracer provider. Maintenance mode (`down`/`up`, `PreventRequestsDuringMaintenance`) was removed in `v0.3.0`.
   - Boot sequence:
     1. **Configuration**: Locate app root, read `.env` + environment, run `Configure(cfg, env)`.
     2. **Packages register**: Call each `Package.Register(registrar)` in listed order (running any child packages registered via `Registrar.Packages` right after their parent).
     3. **Application registers**: Run `Register(registrar)`, build default middleware (`Global`, `Web`, `API`, `Reverb`), apply package middleware, then apply app `Middleware` last; register routes; initialize DB/cache/session/queue/search/mail/workflow subsystems lazily where possible.
     4. **Fail-fast validation**: Collect **all** invalid env vars, route conflicts, health-route collisions, duplicate commands/features/user providers, missing job registrations, and package startup errors into one joined error and exit before serving any request.
     5. **Services**: Construct `services.New(env, app)` once and attach to the `App` (along with any package-owned startup builders registered via `laravel.Builder[T]`).

3. **First-class Package system (`package.go`)**
   - Any type implementing `Register(app *Registrar) error` can contribute settings, services, routes (`Web`, `API`, `Bare`, `Channels`), middleware, views, embedded assets (served at `/vendor/<ns>/<path>` with content hashes), migrations, seeders, commands, jobs, workflows, schedule, listeners, ticks, feature flags, errors (`Ignore`, `DontFlash`, `Render`), log handlers, and custom stores/drivers/mailers/search engines/notification channels/Slack actions.
   - Packages can also bundle child packages via `Registrar.Packages(...)` (deduplicated by type, executed parent-then-child) and expose extensible startup builders via `karu.builder[T](registrar)` that are automatically registered as services after registration finishes.
   - Application options always apply after packages, so an app can override or remove anything a package adds. `Register` must be idempotent.

4. **Direct, thin, idiomatic design**
   - **HTTP kernel**: Global middleware (security headers, trusted hosts, CORS, trim strings, convert empty strings, method spoofing) runs before routing; `TrimStrings` and `ConvertEmptyStrings` transform JSON bodies as well as form input and support wildcard `except` paths. Route-group middleware (`web`: cookie encryption, session, CSRF returning `403` + `X-CSRF-Error: token-mismatch` rather than `419`, auth, Inertia; `api`: stateless JSON errors; `bare`: unprefixed/minimal) runs after routing; `fallback` handles `GET`/`HEAD` only. Unit-of-work `karu.on_finish` / `karu.on_finish_for` callbacks run before the response is sent (and at the end of commands, jobs, scheduled tasks, and ticks); `r.after_response` (renamed from `r.OnFinish`) runs quick cleanup after flushing the response; `r.background` runs supervised post-response work (after transaction commit, waited on during shutdown and tests).
   - **Stateless ORM**: Plain structs with an optional lightweight `model.Model` value/mixin (holding only a weak pool ref and an immutable loaded-relations set — still no ActiveRecord base class, no code generation, and no stateful session/identity map) enabling `relation_loaded()`, accurate `load_missing`, and connection-aware `model.is_same()`. Immutable query builder, fluent `schema.Blueprint` with SQLite table-rebuild emulation, forward-only transactional migrations (no `down` method; `NoTransaction` opt-out for concurrent index builds/backfills).
   - **Typed validation & Precognition**: Structs with `Rules()` and `Sometimes[T]` (distinguishing omitted keys from explicit `null` in `PATCH` requests), automatic type checking, async DB `Unique`/`Exists` rules, inline `rule.field(...)` arguments on `validate_into` / `validate_into_bag` / `query_into`, built-in **Laravel Precognition** (`Precognitive()` route/group, `Precognition-Validate-Only`, `r.is_precognitive()`, `204` live validation), and 422 JSON vs redirect-back-with-errors/old-input responses.
   - **Explicit authentication contracts**: User models explicitly implement `auth.Authenticatable` (and `auth.MustVerifyEmail` when using email verification) instead of relying on field-name reflection.
   - **Lean resource handlers**: Flat packages under `handlers/<resource>/` with `Index`, `Create`, `Store`, `Show`, `Edit`, `Update`, `Destroy` (sub-resources instead of custom verbs). Reusable multi-step domain logic lives in plain functions under `actions/`.

5. **Built-in modern full-stack ecosystem & AI-ready docs**
   - First-party Inertia v3 + Vite + Tailwind + Head/JSON-LD, built-in local Reverb WebSocket server, durable replayable `workflow` engine running on existing queue workers, structured concurrency `task` package, and 70+ Markdown docs bundled right inside the module alongside starter `.agents/skills/`.

---

## 2. Architectural Decisions — Approved Hybrid Stack

Unlike Go (which has a broad stdlib for HTTP/SQL/logging/templates), Python excels through battle-tested, often Rust-accelerated ecosystem libraries. Karu therefore follows a **Hybrid ("Karu Spine + Best-in-Class Python Engines")** architecture — keeping Karu itself lean (~15–25k LOC) while delivering 100% of Laravel for Go's developer experience and cohesion.

| # | Decision | Approved Choice | Rationale |
| --- | --- | --- | --- |
| 1 | **Workspace layout** | Single `uv` workspace monorepo (`/home/anto/Repos/karu`) with `packages/karu/` (core framework + CLI + bundled `docs/`) and `starter/` (full-stack app skeleton). | Atomic cross-cutting changes across framework, CLI, docs, and starter during active development. Can be split into separate repos later if desired. |
| 2 | **Brand, import & CLI** | Distribution `karu`, import `karu` (`from karu import App, Options, web, routing, model, db, inertia, auth, queue, workflow`), CLI `karu` (`karu serve`, `karu migrate`, `karu new <app>`). | Independent Tamil brand (*கரு — core/kernel*), zero trademark overlap with Laravel, crisp 4-letter CLI and import, available on PyPI. |
| 3 | **Runtime & HTTP primitives** | Async-first on ASGI 3.0 leveraging **Starlette's low-level ASGI primitives** (`Request`, `Response`, multipart, streaming, SSE, WebSockets, `StaticFiles`, CORS, TrustedHost) + `uvicorn` / `granian` — **not** wrapping FastAPI or Django. | Full ownership of request lifecycle, middleware order, error rendering, `on_finish`/`background`, WebSockets/Reverb, and `asyncio.TaskGroup` concurrency without Starlette/FastAPI DI or OpenAPI friction. |
| 4 | **Python & toolchain** | **Python 3.12+** (tested on 3.12, 3.13, 3.14), `uv`, `hatchling`, `ruff`, `ty`, `pytest` + `pytest-asyncio` + `pytest-xdist`. | Uses PEP 695 generics (`def query[M](model_cls: type[M]) -> ModelBuilder[M]`), `type` aliases, `asyncio.TaskGroup`, `ExceptionGroup`, and `tomllib`. |
| 5 | **Context & scope** | **Hybrid `contextvars.ContextVar` `AppScope` / `RequestScope`** + explicit `async with app.scope():` override (zero global singletons). | Multiple `App` instances run concurrently in parallel async tasks and `pytest-xdist` workers. Idiomatic call sites (`await model.query(Post).get()`, `config.current()`, `date.now()`) work cleanly without threading `ctx` everywhere. |
| 6 | **Database, query builder, schema & ORM** | **SQLAlchemy Core + Alembic DDL / `batch_alter_table`** *(never SQLAlchemy ORM!)* underneath Karu's immutable `db.table(...)` query builder, fluent `schema.Blueprint`, forward-only transactional migrations, read/write replica routing + sticky writes, and **stateless `@dataclass` `model` ORM** (`psycopg`, `aiosqlite`, `aiomysql`). | Gets 20 years of PostgreSQL/MySQL/SQLite dialect compilation and SQLite table-rebuild edge cases for free while completely avoiding SQLAlchemy ORM's stateful `Session`, identity map, `DetachedInstanceError`, and async lazy-load traps. |
| 7 | **Validation & typed input** | **Pydantic v2 (`pydantic-core`, Rust)** underneath a thin Karu validation facade. | Fast Rust-backed coercion/validation, `Sometimes[T]` via native `model_fields_set` (omitted vs explicit `None` in PATCH), async DB `Unique`/`Exists` rules, error bags, `dont_flash`, and automatic 422 JSON vs redirect-back-with-old-input. |
| 8 | **Ecosystem engines & optional extras** | **Core:** `starlette`, `uvicorn`, `pydantic`, `jinja2`, `httpx`, `cryptography`, `argon2-cffi`, `python-dotenv`, `python-multipart`, `structlog`, `click`, `rich`. **Extras:** `[db]` (`sqlalchemy[asyncio]`, `alembic`), `[postgres]` (`psycopg[binary,pool]`), `[sqlite]` (`aiosqlite`), `[mysql]` (`aiomysql`), `[redis]` (`redis>=5`), `[storage]` (`obstore`), `[mail]` (`aiosmtplib`), `[websockets]` (`websockets`), `[otel]` (`opentelemetry-*`). Utilities like `faker`, `croniter`, and `inflect` are leveraged where appropriate. | Keeps base installs fast and lean while avoiding reimplementing HTTP, crypto, logging, SQL dialects, S3 signing, or SMTP. Search engines (`meilisearch`, `typesense`, `turbopuffer`) use `httpx` directly with zero extra deps. |
| 9 | **What Karu builds custom (~15–25k LOC)** | `App` / `Options` / `Package` / `Registrar` / `ContextVar` scope / fail-fast boot validation, `karu.web` & `karu.routing` ergonomics, stateless `@dataclass` ORM & Laravel-style query/schema/migration facade over SQLAlchemy Core, validation facade, `karu.auth` & typed `Ability[U]` policies, **Inertia v3** + Vite + Head, thin unified `karu.queue` & durable replayable `karu.workflow` (pluggable drivers/stores), local Reverb-compatible ASGI WebSocket server (`reverb:start`), `karu.feature`, and unified `karu.testing` fakes & fluent assertions. | Focuses engineering effort strictly on what makes Karu feel unified and joyful instead of duplicating solved low-level libraries. |

### Python Conventions & Idioms

- **Handlers** receive `r: web.Request` and return `web.Response` (`async def store(r: web.Request) -> web.Response:`).
- **Naming**: `snake_case` functions/methods/modules, `PascalCase` classes/types/dataclasses; predicates prefixed with `is_`, `has_`, `can_`, `should_`.
- **Errors**: Domain/lower-layer code raises typed exceptions (e.g., `NotFoundError`, `UniqueViolationError`, `ValidationError`, or custom subclasses declaring `status_code: int`). Handlers may either raise or return `web.fail(err)` / `web.abort(status)`.
- **Time**: Always read current time via `date.now()` (backed by the scope's `Clock`) so tests can deterministically use `client.travel(...)`.
- **Modular file size**: Keep modules focused and under ~300 lines, split cleanly by responsibility.
- **No `middleware/` app directory shadowing**: Application-specific middleware lives beside its feature module (e.g., `billing/middleware.py`).
- **One-way dependency flow**: `bootstrap` → `handlers`, `jobs`, `commands` → `actions` → `services` → integration packages (`billing`, `geo`, `search`).

---

## 3. Complete Subsystem Mapping (`laravel-go-framework` → `karu`)

Every package and subpackage in `laravel-go-framework` maps cleanly to a module under `karu` with its hybrid underlying engine explicitly identified.

### 3.1 Core Runtime, Configuration, Logging & Tracing

| Go Package | Karu Module | Key APIs & Notes | Underlying Engine |
| --- | --- | --- | --- |
| root (`laravel.go`, `builtin.go`, `package.go`, `once.go`, `background.go`, `finish.go`, `ticks.go`, `listen.go`, `serve.go`, etc.) | `karu` (`app.py`, `options.py`, `registrar.py`, `package.py`, `once.py`, `background.py`, `finish.py`, `ticks.py`, `runner.py`) | `App` (ASGI 3.0 callable), `Options`, `Routes`, `MiddlewareStacks` (incl. `reverb`), `Package` protocol, `Registrar` (incl. `packages()`), `builder()`, `once()` / `once_for()`, `background()`, `on_finish()` / `on_finish_for()`, `Tick`, `run()`, `build_services()` / `services_of()` | Custom (stdlib `asyncio`, `contextvars`) |
| `internal/scope` (+ `internal/*` helpers) | `karu._internal.scope` (+ `dot`, `callsite`, `refusal`, `reload`, `telemetry`, `terminal`, `version`, `views`, `authguard`, `inertiadevtools`, `schemadump`, `querylog`, `querycheck`, `routepattern`, `dbrule`, `socialdrivers`, `reverb`, `modelstate`, `dbpool`, `disposition`, `hostpattern`, `queryarg`) | `ContextVar`-backed `AppScope` / `RequestScope`, `Clock`, `Unit` (per-request `once` memoization & finish callbacks) | Custom (stdlib `contextvars`) |
| `config` | `karu.config` | `Config` dataclasses (`App`, `Server`, `Database`, `Cache`, `Session`, `Queue`, `Redis`, `Mail`, `Filesystems`, `Broadcasting`, `Inertia`, `Search`, `Features`, `Workflow`, `SMS`, `Slack`, `Hashing`, `Log`, `Tracing`, `CORS`), `Env` with typed getters collecting all parse errors at boot (`string()`/`int()`/`bool()` default to `""`/`0`/`False` when fallback omitted), `SERVER_BODY_TIMEOUT` (60s idle body limit), `DB_STICKY` (default `True`), `TRUSTED_PROXIES="*"` (immediate peer only), `read_env()`, `read_testing_env()`, `root()` | `python-dotenv` + Pydantic / dataclasses |
| `log` | `karu.log` | Structured logging with context-bound attrs (`with_`, `without`, `value`, `attrs`), hidden job-propagated attrs (`with_hidden`, `hidden`, `without_hidden`), channels (`stderr`, `daily`, custom `LogHandler`), request ID injection | **`structlog`** (native `contextvars`) |
| `tracing` | `karu.tracing` | `start(name, **attrs)` async context manager, OTLP exporter, option to ignore incoming HTTP trace headers, automatic spans for HTTP, DB, Queue, Workflow, HTTP client | optional `[otel]` (`opentelemetry-*`) |

### 3.2 HTTP Kernel, Routing, Middleware, URLs, Cookies & Sessions

| Go Package | Karu Module | Key APIs & Notes | Underlying Engine |
| --- | --- | --- | --- |
| `web` (incl. `web/renderer`) | `karu.web` | ASGI 3.0 `Kernel`, `Request` (`path_value`, `path_int`, `full_url`, `root`, `host`, `hostname`, `is_secure`, `ip`, `ip_network` for IPv4 / IPv6 `/64`, `is_`, `full_url_with_query`, `bearer_token`, `accepts`, `prefers`, `expects_json`, `is_precognitive`, `is_attempting_precognition`, `validate`, `validate_into_bag`, `bind`, `query`, `file`, `session`, `user`, `after_response`, `background`, `report`), bounded JSON/multipart/form/old-input limits, `Response` builders (`text`, `html`, `json`, `created`, `no_content`, `redirect`, `redirect_route`, `back` ignoring cross-origin/unsafe `Referer`, `view`, `file`, `download`, `disk_file`, `disk_download`, `stream`, `json_stream`, `event_stream` SSE, `with_body`, `fail`, `abort`, `abortf`), `Errors` customization, debug HTML error renderer | **Starlette** ASGI primitives + `python-multipart` + `uvicorn` / `granian` |
| `routing` | `karu.routing` | `Router`, HTTP verb methods (`get`, `post`, `put`, `patch`, `delete`, `options`, `any`, `match`), `redirect`, `view`, `inertia`, `group` (prefix, middleware, name prefix, domain, head metadata, `precognitive()`), `resource` / `singleton` (nested, per-action middleware), `fallback` (`GET`/`HEAD`-only), named route helpers accepting model params in any order / single-param shorthand, parameter constraints, route limits & timeouts, broadcast `Channels` (`private`/`presence` typed to `user: U` auto-rejecting guests with `403`, plus `private_request`/`presence_request`) | Custom facade over **Starlette** routing/WS |
| `middleware` | `karu.middleware` | `Middleware` protocol (`async def handle(r, next)`), `middleware_func`, default stacks (`Global`, `Web`, `API`, `Reverb`): `TrustHosts`, `HandleCORS`, `SecurityHeaders`, `SpoofMethods`, `TrimStrings` & `ConvertEmptyStrings` (also transform JSON bodies, wildcard `except` paths), `EncryptCookies`, `StartSession`, `ValidateCSRFToken` (`403` + `CSRFTokenMismatchError` + `X-CSRF-Error: token-mismatch`), `PreventStaleDatabaseReads`, `CacheHeaders`, `ValidateSignature`, `Throttle`, `RequireFeature` *(no maintenance-mode middleware)* | Custom + **Starlette** CORS / TrustedHost / StaticFiles |
| `urls` | `karu.urls` | `Generator`, `to()`, `route()`, `has()`, `signed_route()`, `temporary_signed_route()`, `temporary_signed_url()`, `verify()` | stdlib (`hmac`) |
| `cookie` | `karu.cookie` | `new()`, `session()`, `forever()`, `forget()`, `encrypt()`, `decrypt()` | stdlib + `karu.crypt` |
| `session` | `karu.session` | `Session` (incl. `value_or(key, default)`), `Store` protocol, `MemoryStore`, `FileStore`, `DatabaseStore` (`create_table()`, separate `sessions` migration with unsigned `user_id`), Redis store (via `karu.redis`), ID generation/validation, garbage collection, flash data, user session invalidation | Custom over DB / Redis / file |

### 3.3 Security, Cryptography, Hashing, Authentication & Authorization

| Go Package | Karu Module | Key APIs & Notes | Underlying Engine |
| --- | --- | --- | --- |
| `crypt` | `karu.crypt` | `Encrypter` (AES-256-GCM authenticated encryption, key rotation via `APP_PREVIOUS_KEYS`), `generate_key()`, `encrypt_string()` / `decrypt_string()`, `encrypt()` / `decrypt()`, `Encrypted[T]` model column type | **`cryptography`** |
| `hash` | `karu.hash` | `Hasher` (`argon2id` default, `bcrypt` compat), `make()`, `check()`, `needs_rehash()`, `PasswordRule` | **`argon2-cffi`** |
| `auth` (incl. `auth/social`) | `karu.auth` & `karu.auth.social` | `Authenticatable` & `MustVerifyEmail` protocols (explicit methods, no field-name reflection), `Session[U]` middleware (`remember_for`), composable `auth.via()` request guards (`.or_()`, `.or_session()`, `.optional()`), `Users[U]` protocol (incl. `find_by_email()`) & `ModelUsers[U]`, `user()`, `check()`, `id()`, `with_user()`, `attempt()`, `attempt_throttled()` (login + IPv4 / IPv6 `/64` network, counted before password check), `via_remember()`, `validate()`, `login()`, `logout()`, `logout_current_device()`, `logout_other_devices()`, `check_password()`, `update_password()`, `Authenticate`, `RedirectIfAuthenticated`, `RequireVerifiedEmail`, `redirect_intended()`, password resets, email verification, auth events (`LoggedIn`, `LoginThrottled`, `PasswordReset`, etc.), typed policies (`Ability[U]`, `GuestAbility[U]`, `authorize()`, `allow()`, `deny()`, `deny_as_not_found()`, `deny_with_status()`), `auth.social` OAuth2 (`google`, `github`, `microsoft` + custom providers + dynamic per-login credentials via `redirect_with` / `user_with`) | Custom + `httpx` (OAuth2) |

### 3.4 Database, Schema, Migrations, ORM, Pagination, Factories, Seeding & Search

| Go Package | Karu Module | Key APIs & Notes | Underlying Engine |
| --- | --- | --- | --- |
| `db` (incl. `mysql`, `postgres`, `sqlite`) | `karu.db` (+ `postgres`, `sqlite`, `mysql`) | Async pool, `Driver` & `Dialect` protocols, dynamic DB password callback (`cfg.database.password`, e.g., RDS IAM), idle connection ping (>1s), automatic single retry on lost connections outside transactions, read/write replica routing + sticky writes (default `True`), `writer()` scope helper, nested transactions via savepoints, `in_transaction()`, `observe_transaction()` / `DB.observe()` (`TransactionObserver`), immutable `Query` builder (`table`, `select`, `where*`, `or_where*`, `where_contains`, `where_contains_if`, `where_eq_if`, `where_in`, `where_null`, `where_between`, `where_exists`, `where_json`, `where_date`, full-text, vector similarity, joins, unions, `order_by`, `latest`/`oldest` defaulting to `created_at`, `group_by`, `limit`, `without_limit`, `offset`, `when`, `lock_for_update`, `insert`, `upsert`, `update`, `delete`, `chunk`, `cursor`, aggregates), raw `exec`/`select`/`select_one`/`cursor`, `JSON[T]` (accepts plain values & `Sometimes[T]`), `Vector`, `QueryListener`, typed DB errors (`NotFoundError`, `MultipleRowsError`, `UniqueViolationError`) | **SQLAlchemy Core** (async engine/dialects/compiler — *no ORM*) + optional `[postgres]` (`psycopg`), `[sqlite]` (`aiosqlite`), `[mysql]` (`aiomysql`) |
| `schema` | `karu.schema` | `Blueprint`, `create()`, `alter()`, `rename()`, `drop()`, `drop_if_exists()`, `drop_all_tables()`, column types/modifiers/defaults/generated/vector columns (`timestamp_tz`, `timestamps_tz`, `soft_deletes_tz`), indexes (incl. PostgreSQL `online()` concurrent builds), foreign keys, check constraints, SQLite table-rebuild emulation, schema introspection, `ensure_vector_extension()`, `without_foreign_key_constraints()`, `schema:dump` | **Alembic Operations (`op` & `batch_alter_table`)** + SQLAlchemy Core Inspector |
| `migrate` (root `migrate.go`) | `karu.migrate` | Forward-only transactional `Migration` runner (`NoTransaction` opt-out), `migrations` table tracking, `migrate`, `migrate:fresh`, `migrate:status`, `make:migration`, schema dump loading on fresh DB, framework table helpers (`cache`, `feature`, `queue`, `session`, `workflow`) | Custom runner over `karu.db` & `karu.schema` |
| `model` | `karu.model` | Stateless `@dataclass` ORM with optional lightweight `model.Model` value/mixin (weak pool ref + immutable loaded-relations set — no ActiveRecord base class, codegen, or session cache) for `relation_loaded()`, connection-aware `model.is_same()`, and `omitzero`/loaded-`null` JSON semantics. Table/column inference + overrides (`table_name()`), `int` / UUIDv7 / lowercase ULID PKs, `Annotated` metadata for `db` options and relationships (`BelongsTo`, `HasOne`, `HasMany`, `BelongsToMany`, `HasOneOfMany`, `HasOneThrough`, `HasManyThrough`, `MorphTo`, `MorphMany`, `MorphToMany`, pivot models). `query(M)`, `find()`, `from_route()` (infers `{model}`), `create()`, `insert_many()`, `first_or_create()`/`update_or_create()`/`update_or_insert()` (mandatory lookup criteria), `upsert()`, `save()`, `update()`, `delete()`, `refresh()`/`fresh()` (writer reads), `replicate()`, `with_()`, `with_where()`, `with_required()`, `with_required_where()`, `load()`, `load_where()`, `load_many_where()`, `has_where()`, `doesnt_have_where()`, `has_count_where()`, `with_count()`/`with_count_where()`/`with_sum()`/`with_avg()`/`with_min()`/`with_max()`/`with_exists()`, inferred optional trailing relation names (`related`, `create_related`, `where_belongs_to`, `attach`/`attach_to`/`attach_missing`/`detach`/`detach_from`/`update_join_row`), writer reads on scoped M2M writes & locking eager loads, `sync`/`toggle`, scopes, hooks, model events (`muted()`), `UniqueRule` / `ExistsRule` | Custom stateless mapper over `karu.db` (SQLAlchemy Core) |
| `pagination` | `karu.pagination` | `Paginator[T]`, `SimplePaginator[T]`, `CursorPaginator[T]`, `Cursor`, `ScrollMetadata` (for Inertia infinite scroll) | Custom (stdlib) |
| `factory` | `karu.factory` | `Factory[M]`, `new(M)`, states, sequences, related factories, seeded `Faker`, `unique()` | Custom + optional `faker` |
| `seed` (root `seed.go`) | `karu.seed` | `Seeder` protocol/dataclass, `db:seed` runner, package seeders before app seeders, model-event muting option | Custom over `karu.db` |
| `search` (incl. `meilisearch`, `typesense`, `turbopuffer`) | `karu.search` (+ `meilisearch`, `typesense`, `turbopuffer`) | `Engine` protocol, `Searchable` field metadata (`Decimal` indexed as numeric), `query(M, terms)` fluent builder (`where_eq_if()`), `database` full-text engine, `discard`, HTTP engines, semantic & hybrid vector search + `Embedder` protocol, sync listener & queued sync (`SEARCH_QUEUE`), debouncing, `search:*` commands | **`httpx`** + `karu.db` |

### 3.5 Validation

| Go Package | Karu Module | Key APIs & Notes | Underlying Engine |
| --- | --- | --- | --- |
| `validation` (incl. `validation/rule`) | `karu.validation` & `karu.validation.rule` | `Sometimes[T]` sentinel (via native `model_fields_set`), **Laravel Precognition** (`Precognitive()`, `Precognition-Validate-Only`, `is_precognitive()`), Pydantic model & `@dataclass` form validation, `validate(cls, data)` / `await r.validate(cls)`, inline `rule.field(...)` rules on `validate_into` / `validate_into_bag` / `query_into`, nested objects & lists (`contains`, `distinct`), skipping DB `Unique`/`Exists` inside failed nested lists/objects, conditional rules, custom messages & labels, custom sync/async rules (`Unique`, `Exists`, `Password`, `CurrentPassword`, file/image MIME rules), `dont_flash`, error bags & old input flashing | **Pydantic v2 (`pydantic-core`, Rust)** + thin Karu facade |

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
| `rate` | `karu.rate` | `Limit`, `Quota`, `TooManyAttemptsError`, guest/login limits by IPv4 address or IPv6 `/64` network (`r.ip_network()`), `per_second()`, `per_minute()`, `per_hour()`, `per_day()`, `per()`, `attempt()`, `check()`, `hit()`, `clear()` | Custom over `karu.cache` |
| `storage` | `karu.storage` | `Disk`, `File`, `Metadata`, `SignedRequest`, `local` / `public` (mounted as explicit `GET|HEAD|PUT` routes at `/storage`) / `s3` (`connect_timeout` & `timeout`) / `memory` fake drivers, `build()`, `stat()` (replaces `metadata`), `path()` / `disk.path()`, streams, copy/move, temporary signed URLs (signed download filenames & upload content types) | **`obstore`** (Rust, optional `[storage]`) + local stdlib |
| `feature` | `karu.feature` | `Scope`, `Global`, `Flag[S, V]`, `define()`, `active()`, `value()`, `activate()`, `activate_with()`, `deactivate()`, `forget()`, `all()`, `load()`, `for_everyone()`, `MemoryStore`, `DatabaseStore`, `RequireFeature` middleware, `feature:purge` | Custom over `karu.db` / `karu.lottery` |

### 3.8 Events, Queues, Workflows, Scheduling, Tasks, Broadcasting, HTTP Client & Process

| Go Package | Karu Module | Key APIs & Notes | Underlying Engine |
| --- | --- | --- | --- |
| `event` | `karu.event` | `Dispatcher`, `listen(EventT)`, `listen_at_dispatch(EventT)`, `has_listeners(EventT)`, sync & queued listeners, `dispatch()`, `muted()`, after-commit transaction awareness | Custom (stdlib) |
| `queue` (incl. `redisqueue`, `sqsqueue`) | `karu.queue` (+ `redis`, `sqs`) | `Queue`, `Driver` / `BulkPusher` / `Sizer` / `Failer` protocols, `sync`, `database`, `redis`, `sqs`, `discard` (pluggable custom drivers e.g. `saq`/`procrastinate`), unique jobs (`unique=True`, `unique_id()`, `unique_for`), job serialization (incl. model references), `dispatch()`/`dispatch_sync()`/`bulk()`, retries/backoff/timeouts, debouncing, job middleware, `Chain`, `Batch`, failed jobs table, `JobProcessed.err`, worker with concurrency & graceful shutdown, `queue:*` commands (`queue:clear` production confirmation), `make:job` | Custom thin async core over DB / Redis / `httpx` |
| `workflow` | `karu.workflow` | Durable replayable workflows on top of `queue`: `Run`, `runs(filter)` (`RunSummary`), `retry(run_id)`, `cancel()` (lets active step finish), `step()` / `do()`, parallel steps, `sleep()`, `wait()` / `resume()`, typed tokens (`claim_token()`), resume URLs, `Inbox[T]`, `tries`/`backoff`/`timeout`/`fatal()`, `start()`, `MemoryStore`, `DatabaseStore` (5 tables), lifecycle events, CLI commands | Custom over `karu.queue` & `karu.db` |
| `schedule` | `karu.schedule` | `Schedule`, `Task`, cron parser, fluent intervals, overlap locks, events, `schedule:run`, `schedule:work`, `schedule:list` | Custom + cron parser (`croniter` optional) |
| `task` | `karu.task` | Structured concurrency propagating `ContextVar` scope: `run()`, `both()`, `Group`, `map(items, concurrency, fn)`, `each()`, `first()`, `timeout()`, `sleep()`, `go()`, plus server `Ticks` | stdlib **`asyncio.TaskGroup`** |
| `broadcast` (+ `reverb.go`, `internal/reverb`) | `karu.broadcast` & `karu.reverb` | `Channel` (`public`, `private`, `presence`), `Event`, `Broadcaster`, `reverb`/`log`/`discard` connections, `/broadcasting/auth`, `to_others()`, queued & immediate send, built-in local Reverb-compatible ASGI WebSocket server (`reverb:start` with `MiddlewareStacks.reverb` & untrusted `channel_data` hardening) | Custom over **Starlette WS** / optional `[websockets]` |
| `httpclient` | `karu.httpclient` | Fluent immutable `Client`: `get`/`post`/`put`/`patch`/`delete`, `*_json`, `stream`, `base_url`, `url_parameters`, `token`, `basic_auth`, `form`, `multipart`, `attach`, retries/timeouts, `ensure_successful()`, typed errors | **`httpx.AsyncClient`** (+ `MockTransport` for `HttpFake`) |
| `process` | `karu.process` | Async subprocess wrapper: `run()`, `shell()`, `start()`, `start_shell()`, `dir`, `timeout`, `idle_timeout`, `env`, `input`, `stdout`, `stderr`, `quietly`, `ensure_successful()`, `Result`, typed errors | stdlib `asyncio.create_subprocess_*` |

### 3.9 Communication

| Go Package | Karu Module | Key APIs & Notes | Underlying Engine |
| --- | --- | --- | --- |
| `mail` (incl. `resend`, `ses`) | `karu.mail` (+ `resend`, `ses`) | `Mailable`, `Email`, `Message`, `Address`, `Attachment`, `Transport` protocol, `log`, `smtp`, `resend`, `ses`, Jinja2/markdown mail views, `to()`/`send()`/`queue()`/`render()` | optional `[mail]` (`aiosmtplib`) + **`httpx`** |
| `notification` | `karu.notification` | `Notification`, `Channel` / `new_channel()`, `Messages`, `Routes`, `send()`, `queue()`, `send_all()`, `queue_all()` | Custom over `mail`, `sms`, `slack`, `queue` |
| `sms` | `karu.sms` | `Texter`, `Message`, `Text`, `Sender` protocol, `log`, `telnyx`, `normalize()`, `to()`, `use()` | **`httpx`** |
| `slack` | `karu.slack` | `Bot`, `Action`, `Interaction`, `Interactions` (signature verification), Block Kit builders, `authorize_url()`, `install()`, queued actions | **`httpx`** |

### 3.10 Utilities

| Go Package | Karu Module | Key APIs & Notes | Underlying Engine |
| --- | --- | --- | --- |
| `str` | `karu.str` | Case conversions, `plural`/`singular`, `slug`, `uuid`, `uuid7`, lowercase `ulid` default, `password`, `squish`, masking, truncation | stdlib (optional `inflect`) |
| `date` | `karu.date` | Clock-aware `now()`, calendar `Date`, helpers (`is_past`, `is_today`, `start_of_day`, `add_months`, `diff_in_days`, etc.) | stdlib `datetime` |
| `number` | `karu.number` | `format`, `currency`, `cents`, `file_size`, `abbreviate`, `percentage`, `ordinal` | stdlib |
| `numeric` | `karu.numeric` | `Decimal` helpers (`parse`, `from_int`, exact DB/JSON serialization) | stdlib `decimal` |
| `lottery` | `karu.lottery` | `Lottery`, `odds()`, `always_win()`, `always_lose()`, `fix()` | stdlib |
| `inspiring` | `karu.inspiring` | Sample quotes utility used by starter `inspire` command | stdlib |

### 3.11 Console & Testing Fakes

| Go Package | Karu Module | Key APIs & Notes | Underlying Engine |
| --- | --- | --- | --- |
| `console` | `karu.console` | `Console`, `Command` protocol, `Argument`, flag/option parsing, isolatable commands (`--isolated[=code]`, `Isolation`), styled output, interactive prompts/menus/`c.search()` dynamic prompt/`c.confirm_to_proceed()`/validation, progress bars & spinners, shutdown signals, all built-in commands (`help`, `list`, `serve`, `reverb:start`, `route:list`, `event:list`, `key:generate`, `cache:*`, `migrate*`, `schema:dump`, `db:seed`, `make:*`, `vendor:publish`, `feature:purge`, `search:*`, `queue:*`, `schedule:*`, `workflow:*`) | **`click`** + **`rich`** |
| `laraveltest` | `karu.testing` | `TestClient`, `env()`, `config()`, `get_route()`, `find()`, `refresh()`, `refresh_database`, `seed_once`, `fake_disk()`, `queue()`, `lottery()`, `travel()`, `with_precognition()`, `command()` (`answer()`, `answer_search()`, `signal()`), `context()` | Custom + **`httpx.ASGITransport`** |
| `webtest` | `karu.testing.web` | Fluent HTTP `Response` assertions (status, redirect, header, download, content, `assert_see_text()` / `assert_dont_see_text()` / `assert_see_text_in_order()`, validation, `assert_successful_precognition()`, JSON path, Inertia props incl. `assert_prop_count()`, view, head metadata), `fake_file()`, `fake_image()` | Custom |
| `broadcasttest`, `eventtest`, `httpclienttest`, `mailtest`, `notificationtest`, `processtest`, `queuetest`, `slacktest`, `smstest`, `workflowtest` | `karu.testing.<name>` | Dedicated first-class fakes (`BroadcastFake`, `EventFake`, `HttpFake`, `MailFake`, `NotificationFake`, `ProcessFake`, `QueueFake` incl. `assert_batched_job`, `assert_batched_job_times`, `batched_jobs`, `SlackFake`, `SmsFake`, `WorkflowFake`) | Custom (`httpx.MockTransport` for `HttpFake`) |

---

## 4. Phased Implementation Roadmap (Phases 0–8)

Every phase delivers a working, tested vertical slice with explicit exit criteria before moving on.

### Phase 0 — Workspace Skeleton, Tooling & CI Foundation *(Complete)*
- **Deliverables**:
  - `uv` workspace `pyproject.toml` covering `packages/karu` and `starter/` (`LICENSE`, `AGENTS.md`, `README.md`, `packages/karu/pyproject.toml`, `packages/karu/src/karu/{__init__.py,cli.py,py.typed}`, `starter/{pyproject.toml,README.md}`, `tests/test_smoke.py`).
  - Configured `ruff`, `ty`, `pytest` + `pytest-asyncio` + `pytest-xdist`, and `.github/workflows/ci.yml` (Python 3.12 / 3.13 / 3.14 matrix).
- **Exit criteria**: `uv sync --dev`, `uv run karu --version`, `uv run ruff check .`, `uv run ruff format --check .`, `uv run ty check packages/karu/src tests`, and `uv run pytest` all pass cleanly.

### Phase 1 — Core Runtime, Config, HTTP Kernel, Routing & Testing Core
- **Packages**: `karu._internal.scope`, `karu.config` (`string()`/`int()`/`bool()` empty defaults, `SERVER_BODY_TIMEOUT`, `DB_STICKY=True`, `TRUSTED_PROXIES="*"` peer-only), `karu.log` (`structlog`), `karu.web` (Starlette ASGI primitives, `ip_network`, `after_response`, `Response.with_body`, bounded JSON/multipart/form/old-input limits, safe `back()`), `karu.routing` (`GET`/`HEAD`-only `fallback`, model-order-independent named routes), `karu.urls`, `karu.cookie`, `karu.crypt`, `karu.middleware` (global stack: `TrustHosts`, `HandleCORS`, `SecurityHeaders`, `SpoofMethods`, `TrimStrings` & `ConvertEmptyStrings` incl. JSON bodies and wildcard `except`, `CacheHeaders`, `ValidateSignature`), `karu` (`App`, `Options`, `MiddlewareStacks` incl. `reverb`, `Registrar` incl. `packages()`, `builder()`, `Package`, `once`/`once_for`, `on_finish`/`on_finish_for`, `background`, startup error aggregation), `karu.console` (core CLI + `help`, `list`, `serve`, `route:list`, `key:generate`, `c.search`, `confirm_to_proceed`, isolatable `Isolation`/`--isolated`), `karu.testing` + `karu.testing.web` (`TestClient` via `httpx.ASGITransport`, `get_route`, HTTP/JSON/header/cookie/redirect/`assert_see_text*` assertions, `answer_search`, clock `travel`).
- **Exit criteria**: Minimal ASGI app serves routes, groups, resources, named & signed URLs, streaming/SSE, debug & prod error pages, and custom packages (incl. child packages and builders); parallel isolated `TestClient` suite passes with zero global state leakage.

### Phase 2 — Database Engine, Schema Builder, Forward-Only Migrations & Stateless ORM
- **Packages**: `karu.db` (SQLAlchemy Core async engine; `sqlite` and `postgres` drivers first, `mysql` next; dynamic DB password callback, idle connection ping >1s, single retry on lost connection outside transactions, immutable `Query` builder incl. `where_contains`/`where_contains_if`/`where_eq_if`/`without_limit`/`latest()` defaulting to `created_at`, nested savepoint transactions, `in_transaction()`, `observe_transaction()`/`DB.observe()`, `writer()` scope helper, read/write replicas + sticky writes default `True`, `JSON` accepting plain values/`Sometimes[T]`, `Vector`, `QueryListener`), `karu.schema` (Alembic `op` & `batch_alter_table`, `Blueprint` incl. `timestamp_tz`/`timestamps_tz`/`soft_deletes_tz`, introspection, `schema:dump`), `karu.migrate` (`migrate`, `migrate:fresh`, `migrate:status`, `make:migration`), `karu.model` (stateless `@dataclass` ORM with optional lightweight `model.Model` loaded-relation/connection state, int/UUIDv7/lowercase ULID PKs, all relationships incl. polymorphic & pivot models, `_where` constrained relation helpers, `with_required`/`with_required_where`, inferred optional trailing relation names, writer reads on `fresh`/`refresh`/scoped M2M writes/locking eager loads, mandatory lookup criteria on `first_or_create`/`update_or_create`/`update_or_insert`, aggregates, hooks, events, route model binding inferring `{model}`), `karu.pagination`, `karu.factory`, `karu.seed` (`db:seed`), `karu.str` (lowercase ULID default), `karu.date`, `karu.number`, `karu.numeric`, `karu.testing` (`RefreshDatabase`, `find()`, `refresh()` + DB assertions).
- **Exit criteria**: Full CRUD, relationship, migration, SQLite batch rebuild, replica/sticky-write, transaction observer, lost-connection retry, pagination, factory, and seeder test suites pass identically on SQLite in-memory and PostgreSQL.

### Phase 3 — Validation, Sessions, Cache, Auth & Authorization
- **Packages**: `karu.validation` + `karu.validation.rule` (Pydantic v2 facade, `Sometimes[T]`, **Laravel Precognition** via `Precognitive()`/`is_precognitive()`/`Precognition-Validate-Only`, inline `rule.field(...)` on `validate_into`/`validate_into_bag`/`query_into`, async DB `Unique`/`Exists` skipped inside failed nested lists/objects, file/image rules, custom rules, error bags, old input flashing), `karu.session` (`memory`, `file`, `database` with separate `sessions` migration & unsigned `user_id`, `redis`, `value_or` + `StartSession`, `ValidateCSRFToken` returning `403` + `X-CSRF-Error: token-mismatch`, `EncryptCookies`), `karu.cache` (`memory`, `file`, `database`, `redis`, `failover`, `discard`, lazy `use`/`memo`/`lock`/`restore_lock`/`force_release_lock`, `flexible`, atomic locks, `cache:clear`, `cache:prune`), `karu.redis` (`from_()`, `manager()`), `karu.rate` (`Throttle` middleware, IPv4 / IPv6 `/64` network limits), `karu.hash` (`argon2-cffi`), `karu.auth` (`Authenticatable` & `MustVerifyEmail` protocols, `Session[U]` with `remember_for`, composable `auth.via()` guards, `ModelUsers`, custom providers with `find_by_email`, login/`attempt_throttled`/logout/`logout_current_device`/`via_remember`/password-reset/email-verification, auth events, typed `Ability` policies, `auth.social` OAuth2 with dynamic per-login credentials), `karu.testing.web` (`with_precognition()`, `assert_successful_precognition()`).
- **Exit criteria**: End-to-end authenticated CRUD, Precognition live validation, session rotation, `403` CSRF enforcement, IPv6 `/64` rate limiting, password reset, email verification, OAuth2 callback flow, and policy authorization tests pass.

### Phase 4 — Views, Vite, Head Metadata, Inertia v3 & Starter Application
- **Packages**: `karu.view` (Jinja2 + namespaces + overrides + `vendor:publish`), `karu.vite` (HMR dev server + manifest + CSP nonce), `karu.head` (+ `jsonld`), `karu.inertia` (full Inertia v3 protocol: deferred/optional/always/merge/deep_merge/scroll/once/live props, `None` → `null`, flash, history encryption, SSR with title deduplication, DevTools with `INERTIA_DEVTOOLS_HOSTS`, error pages, `assert_inertia` incl. `assert_prop_count` assertions).
- **Starter app (`starter/`)**: Mirror `/home/anto/Repos/laravel-go` (`bootstrap/app.py`, `routes/`, `handlers/welcome/`, `models/user.py` implementing `Authenticatable`, `services/services.py`, `database/` with separate `sessions` migration, `commands/`, `events/`, `listeners/`, `jobs/`, `resources/` React + TypeScript + Tailwind + Inertia v3 + Vite, `tests/`, `.agents/skills/`).
- **CLI scaffolder**: `karu new <app>`.
- **Exit criteria**: Starter app boots via `karu serve` + Vite, renders Welcome & Error Inertia pages in a real browser (Playwright verified), and passes its own feature test suite.

### Phase 5 — Events, Queues, Scheduler, Concurrency Tasks & Durable Workflows
- **Packages**: `karu.event` (`has_listeners`, `event:list` + `EventFake`), `karu.task` (`asyncio.TaskGroup`: `run`, `both`, `Group`, `map`, `each`, `first`, `timeout`, `go`, `sleep`, `Ticks`), `karu.queue` (`sync`, `database`, `redis`, `sqs`, `discard`, pluggable drivers, unique jobs via `unique`/`unique_id()`/`unique_for`, worker loop with concurrency & graceful shutdown, retries/backoff/timeouts, debouncing, job middleware, chains, batches, failed jobs, `JobProcessed.err`, model refs, `queue:*` commands incl. `queue:clear` prod confirmation, `make:job`, `QueueFake` incl. batch assertions `assert_batched_job`/`assert_batched_job_times`/`batched_jobs`), `karu.schedule` (cron, fluent intervals, overlap locks, `schedule:run`/`schedule:work`/`schedule:list`), `karu.workflow` (durable replayable runs, `runs()`/`RunSummary`, `retry()`, non-preemptive `cancel()`, steps, parallel steps, sleep, wait/resume/tokens/inboxes, `database`/`memory` stores, `workflow:*` commands, `WorkflowFake`).
- **Exit criteria**: Multi-step durable workflow survives simulated worker restarts, suspends cleanly on sleep/wait without tying up a worker, resumes via typed token/URL, retries cleanly after failure, and completes identically on `memory` and `database` stores.

### Phase 6 — Storage, HTTP Client, Process, Mail, Notifications, SMS & Slack
- **Packages**: `karu.storage` (`obstore` for S3 with `connect_timeout`/`timeout`, local/public mounted as explicit `GET|HEAD|PUT` routes, memory, `build()`, `stat()`, `path()`, signed URLs with download filenames & upload content types + `StorageFake`), `karu.httpclient` (fluent `httpx.AsyncClient` wrapper + retries/pools + `HttpFake`), `karu.process` (async subprocess + `ProcessFake`), `karu.mail` (`log`/`smtp` via `aiosmtplib`/`resend`/`ses` + markdown views + queueing + `MailFake`), `karu.notification` (multi-channel + `NotificationFake`), `karu.sms` (`log`/`telnyx` + `SmsFake`), `karu.slack` (Block Kit + signed interactive actions + `SlackFake`).
- **Exit criteria**: Every subsystem passes end-to-end integration tests with local fakes/containers (e.g., Mailpit/SMTP, Moto/S3) and exposes complete test-fake APIs.

### Phase 7 — Broadcasting (Reverb), Feature Flags, Search & Tracing
- **Packages**: `karu.broadcast` + `karu.reverb` (built-in local ASGI WebSocket server via `reverb:start` with `MiddlewareStacks.reverb` and untrusted `channel_data` hardening, public/private/presence channels with typed `user: U` auth, `/broadcasting/auth`, `to_others`, Echo & Inertia Live Props integration, `BroadcastFake`), `karu.feature` (scoped persistent flags + `karu.lottery` + `RequireFeature` + `feature:purge`), `karu.search` (`database` full-text + `pgvector` semantic/hybrid + `meilisearch`/`typesense`/`turbopuffer` over `httpx`, `where_eq_if()`, `Decimal` numeric indexing + `search:*` commands), `karu.tracing` (OpenTelemetry auto-instrumentation across HTTP, DB, Queue, Workflow, HTTP client, option to ignore incoming HTTP trace headers).
- **Exit criteria**: Live WebSocket broadcast reaches a browser/Echo client via `reverb:start`; full-text/semantic search and scoped feature flags pass integration tests.

### Phase 8 — Complete Bundled Docs, Agent Skills, Benchmarks & v0.1.0 Release Polish
- **Deliverables**:
  - Complete version-matched Markdown documentation (`packages/karu/src/karu/docs/*.md`, mirroring the 70+ guides in `laravel-go-framework/docs/`) bundled inside the published wheel.
  - Starter `.agents/skills/*` (`writing-karu-apps`, `database-and-models`, `validation-and-input`, `auth-and-authorization`, `queues-and-workflows`, `testing-karu-apps`, `inertia-frontend`, `upgrading-karu`).
  - Hot-path benchmarks (ASGI request overhead, router dispatch, ORM query/hydration overhead).
  - Full cross-database CI matrix (SQLite, PostgreSQL, MySQL, Redis), security audit, and `v0.1.0` release packaging.

---

## 5. Verification & Quality Strategy

- **Unit & Integration Tests**: Parallelized with `pytest` + `pytest-xdist` (`pytest-asyncio`). Cross-database suites run against SQLite in-memory by default and PostgreSQL/MySQL/Redis in integration CI.
- **Static Checks**: `ruff check`, `ruff format --check`, and `ty check` enforced on every phase and CI run.
- **Browser / End-to-End Verification**: Starter app verified in a real browser via Playwright (Inertia v3 navigation, Vite HMR/build, CSRF, auth flows, WebSockets/Reverb, error pages).
- **Architecture Hygiene**: Keep source files focused and under ~300 lines, enforce zero global state via parallel multi-app tests, and never ship a subsystem without its corresponding test fake.
