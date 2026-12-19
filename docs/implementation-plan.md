# Laravel Py — Architecture & Implementation Plan

> **Reference baseline:** Explored directly from local checkouts of [`laravel/go`](https://github.com/laravel/go) (`/home/anto/Repos/laravel-go`) and [`laravel/go-framework`](https://github.com/laravel/go-framework) (`/home/anto/Repos/laravel-go-framework`, `v0.2.0` / `0.x`).

This document defines the architecture, Python design decisions, complete subsystem mapping, and phased implementation roadmap for **Laravel Py** — a full-stack, async-first Python web framework modeled on Laravel for Go.

---

## 1. Architectural Analysis of Laravel for Go (Reference Baseline)

`laravel-go-framework` contains **121,192 LOC** of non-test Go source across **36 root source files** (9,228 LOC) and **60 subdirectories** (including `internal/` and 12 `*test` packages), built on roughly **19 direct third-party dependencies** (`pgx`, `mysql`, `sqlite`, `go-redis`, `godotenv`, `cors`, `mimetype`, `go-pluralize`, `opentelemetry`, `x/crypto`, `x/net`, `x/sys`, `x/term`, `protobuf`, `go-cmp`).

`laravel-go` is a lean, batteries-included full-stack starter application with React + TypeScript + Tailwind + Inertia v3 + Vite Plus + bundled `.agents/skills/`.

### Five Core Architectural Pillars

1. **Zero global state (`internal/scope`, `scope.go`)**
   - Every unit of work — HTTP request, queued job, console command, scheduled task, workflow step, or test client — runs with an isolated `appScope` (or `requestScope` for HTTP requests).
   - That scope carries the `App` reference, `Config`, controllable `Clock`, `Services`, memoized per-request values (`Once` / `OnceFor`), memoized cache reads (`cache.Memos`), feature flag evaluation cache, request-scoped URL root, and active database transaction / write-tracking state.
   - Because nothing lives in package globals, every test builds an independent `App` via `tests.New(t)` and runs in parallel with isolated routes, config, clock, sessions, and database transactions.

2. **Explicit application wiring (`bootstrap/app.go`, `laravel.Options`)**
   - `bootstrap/app.go` returns a single `laravel.Options` struct listing: `Config` / `Configure`, `Env`, `Packages`, `Routes` (`Web`, `API`, `APIPrefix`, `Bare`, `Health`, `Channels`), `Middleware`, `Users`, `Views`, `ViewFuncs`, `Errors`, `Password`, `Head`, `Logger` / `LogHandler`, `Drivers`, `QueryListener`, `Cache` / `CacheStores`, `SessionStores`, `DB`, `Migrations`, `Schema`, `Seeders`, `Morphs`, `Searchable` / `SearchEngines` / `SearchEmbedder`, `Commands`, `Listeners`, `Features` / `FeatureStore`, `Mailers`, `SlackActions`, `Jobs`, `Workflows` / `WorkflowStore`, `Register`, `Services`, `QueueConnections`, `NotificationChannels`, `SocialProviders`, `HTTP`, `Lottery`, `Ticks`, `Schedule`, and `TracerProvider`.
   - Boot sequence:
     1. **Configuration**: Locate app root, read `.env` + environment, run `Configure(cfg, env)`.
     2. **Packages register**: Call each `Package.Register(registrar)` in listed order.
     3. **Application registers**: Run `Register(registrar)`, build default middleware (`Global`, `Web`, `API`), apply package middleware, then apply app `Middleware` last; register routes; initialize DB/cache/session/queue/search/mail/workflow subsystems lazily where possible.
     4. **Fail-fast validation**: Collect **all** invalid env vars, route conflicts, health-route collisions, duplicate commands/features/user providers, missing job registrations, and package startup errors into one joined error and exit before serving any request.
     5. **Services**: Construct `services.New(env, app)` once and attach to the `App`.

3. **First-class Package system (`package.go`)**
   - Any type implementing `Register(app *laravel.Registrar) error` can contribute settings, services, routes (`Web`, `API`, `Bare`, `Channels`), middleware, views, embedded assets (served at `/vendor/<ns>/<path>` with content hashes), migrations, seeders, commands, jobs, workflows, schedule, listeners, ticks, feature flags, errors (`Ignore`, `DontFlash`, `Render`), log handlers, and custom stores/drivers/mailers/search engines/notification channels/Slack actions.
   - Application options always apply after packages, so an app can override or remove anything a package adds. `Register` must be idempotent.

4. **Direct, thin, idiomatic design**
   - **HTTP kernel**: Global middleware (security headers, trusted hosts, CORS, trim strings, convert empty strings, method spoofing) runs before routing; route-group middleware (`web`: cookie encryption, session, CSRF, auth, Inertia; `api`: stateless JSON errors; `bare`: unprefixed/minimal) runs after routing; `r.OnFinish` runs quick cleanup after sending; `r.Background` runs supervised post-response work (after transaction commit, waited on during shutdown and tests).
   - **Stateless ORM**: Plain structs with no active-record base class, no code generation, no identity map. Immutable query builder (`db.Table("posts").WhereGt(...)`), fluent `schema.Blueprint` with SQLite table-rebuild emulation, forward-only transactional migrations (no `down` method; `NoTransaction` opt-out for concurrent index builds/backfills).
   - **Typed validation**: Structs with `Rules()` and `Sometimes[T]` (distinguishing omitted keys from explicit `null` in `PATCH` requests), automatic type checking, async DB `Unique`/`Exists` rules, and 422 JSON vs redirect-back-with-errors/old-input responses.
   - **Lean resource handlers**: Flat packages under `handlers/<resource>/` with `Index`, `Create`, `Store`, `Show`, `Edit`, `Update`, `Destroy` (sub-resources instead of custom verbs). Reusable multi-step domain logic lives in plain functions under `actions/`.

5. **Built-in modern full-stack ecosystem & AI-ready docs**
   - First-party Inertia v3 + Vite + Tailwind + Head/JSON-LD, built-in local Reverb WebSocket server, durable replayable `workflow` engine running on existing queue workers, structured concurrency `task` package, and 70+ Markdown docs bundled right inside the module alongside starter `.agents/skills/`.

---

## 2. Key Python Design Decisions & Trade-offs (Proposed Defaults)

These are the recommended defaults for Laravel Py. Confirm or adjust before Phase 0 begins.

| # | Decision | Recommended Default | Rationale & Alternative |
| --- | --- | --- | --- |
| 1 | **Repository & packaging layout** | Single `uv` workspace monorepo (`laravel-py`) containing `packages/laravel-py/` (core framework + bundled `docs/` + CLI entrypoint) and `starter/` (full-stack app skeleton tested directly in CI). | Easier atomic cross-cutting changes between framework, CLI, docs, and starter during early development. *(Alternative: split into `laravel-py` and `laravel-py-framework` repos like Go once APIs stabilize.)* |
| 2 | **Distribution & import name** | PyPI distribution `laravel-py`, top-level import package `laravel` (e.g., `from laravel import App, Options, web, routing, model, db, inertia, auth, queue, workflow`). | Cleanest ergonomics matching `go.laravel.com` → `laravel`. *(Alternative: import name `laravel_py`.)* |
| 3 | **Runtime & concurrency model** | **Async-first on ASGI 3.0**, built directly on the ASGI 3.0 protocol (served via `uvicorn` or `granian`) — **not** wrapping FastAPI or Django. | Full ownership of request lifecycle, middleware order, error rendering, streaming/SSE, WebSockets/Reverb, `on_finish`/`background`, and `asyncio.TaskGroup` concurrency without Starlette/FastAPI impedance mismatches. Sync helper functions remain usable where pure computation is involved; I/O APIs are consistently `async def`. |
| 4 | **Python version & toolchain** | **Python 3.12+** (tested through 3.14), managed with `uv`, lint/format with `ruff`, typecheck with `ty`, test with `pytest` + `pytest-asyncio` + `pytest-xdist`. | Uses PEP 695 generics (`def query[M](model_cls: type[M]) -> ModelBuilder[M]`), `type` aliases, `asyncio.TaskGroup`, `ExceptionGroup`, and `tomllib`. |
| 5 | **Context & scope propagation** | **Hybrid `ContextVar` + explicit scope override.** Active `AppScope` / `RequestScope` is bound into a `contextvars.ContextVar` by the ASGI kernel, CLI runner, job/workflow runner, scheduler, and `TestClient`. | Zero global singletons (multiple `App` instances run concurrently in parallel async tasks and `pytest-xdist` workers). Call sites stay idiomatic (`await model.query(Post).get()`, `config.current()`, `date.now()`), while `async with app.scope():` and optional explicit `ctx=` arguments support multi-app or custom-context code. |
| 6 | **Database, query builder & ORM** | **Purpose-built dialect-aware SQL compiler + stateless `@dataclass` ORM** directly over `psycopg` v3 (async), `aiosqlite`, and `aiomysql` — **not** wrapping SQLAlchemy ORM. | Avoids SQLAlchemy's stateful session, identity map, `DetachedInstanceError`, and async lazy-loading pitfalls. Mirrors Laravel Go's immutable query builder, fluent `schema.Blueprint` (with SQLite table rebuilds), forward-only migrations, read/write replica routing + sticky writes, and plain `@dataclass` models with `Annotated` column/relation metadata. |
| 7 | **Validation & typed input** | **Typed `@dataclass` forms + Laravel rule engine** (with optional Pydantic model interop adapter). | First-class `Sometimes[T]` sentinel for PATCH omitted-vs-null semantics, typed `await r.validate(StorePost)` / `await r.bind(...)` (body only) and `r.query(PostFilters)` (query string only), sync & async rules (`Unique(Post)`, `Exists(User)`, `File`, `Image`, `Password`, `CurrentPassword`), custom messages/labels, `dont_flash`, error bags, and automatic 422 JSON vs redirect-back handling. |
| 8 | **Dependencies & optional extras** | Keep core dependencies lean; put heavy/external drivers behind optional extras. | **Core:** `uvicorn` (or `granian`), `httpx`, `jinja2`, `cryptography`, `argon2-cffi` (plus `bcrypt` compat), `python-dotenv`, `python-multipart`, `rich`. **Extras:** `[postgres]` (`psycopg[binary,pool]`), `[sqlite]` (`aiosqlite`), `[mysql]` (`aiomysql`), `[redis]` (`redis>=5`), `[s3]` (`aioboto3` or SigV4 over `httpx`), `[otel]` (`opentelemetry-*`), `[websockets]` (`websockets`). Search engines (`meilisearch`, `typesense`, `turbopuffer`) use `httpx` directly with zero extra deps. |

### Python Conventions & Idioms

- **Handlers** receive `r: web.Request` and return `web.Response` (`async def store(r: web.Request) -> web.Response:`).
- **Naming**: `snake_case` functions/methods/modules, `PascalCase` classes/types/dataclasses; predicates prefixed with `is_`, `has_`, `can_`, `should_`.
- **Errors**: Domain/lower-layer code raises typed exceptions (e.g., `NotFoundError`, `UniqueViolationError`, `ValidationError`, or custom subclasses declaring `status_code: int`). Handlers may either raise or return `web.fail(err)` / `web.abort(status)`.
- **Time**: Always read current time via `date.now()` (backed by the scope's `Clock`) so tests can deterministically use `client.travel(...)`.
- **Modular file size**: Keep modules focused and under ~300 lines, split cleanly by responsibility.
- **No `middleware/` app directory shadowing**: Application-specific middleware lives beside its feature module (e.g., `billing/middleware.py`).
- **One-way dependency flow**: `bootstrap` → `handlers`, `jobs`, `commands` → `actions` → `services` → integration packages (`billing`, `geo`, `search`).

---

## 3. Complete Subsystem Mapping (`laravel-go-framework` → `laravel-py`)

Every package and subpackage in `laravel-go-framework` (including root files, `internal/`, and `*test` packages) maps cleanly to a module under `laravel`.

### 3.1 Core Runtime, Configuration, Logging & Tracing

| Go Package | Python Module | Key APIs & Notes | Dependencies |
| --- | --- | --- | --- |
| root (`laravel.go`, `builtin.go`, `package.go`, `once.go`, `background.go`, `ticks.go`, `listen.go`, `serve.go`, `queues.go`, `queues_*`, `migrate.go`, `seed.go`, `mailers.go`, `notifications.go`, `texts.go`, `slackactions.go`, `reverb.go`, `search_commands.go`, `schedule_commands.go`, `workflows.go`, `feature.go`, `caches.go`, `storage.go`, `views.go`, `tracing.go`, `users.go`, `report.go`, `deliveries.go`, `broadcasting.go`, `router.go`, `command.go`, `make_*.go`, `vendor_publish.go`) | `laravel` (`app.py`, `options.py`, `registrar.py`, `package.py`, `once.py`, `background.py`, `ticks.py`, `runner.py`) | `App` (ASGI 3.0 callable), `Options`, `Routes`, `MiddlewareStacks`, `Package` protocol, `Registrar`, `once()` / `once_for()`, `background()`, `Tick`, `run()`, `build_services()` / `services_of()` | stdlib |
| `internal/scope` (+ `internal/*` helpers) | `laravel._internal.scope` (+ `dot`, `callsite`, `refusal`, `reload`, `telemetry`, `terminal`, `version`, `views`, `authguard`, `inertiadevtools`, `schemadump`, `querylog`, `querycheck`, `routepattern`, `dbrule`, `socialdrivers`, `reverb`) | `ContextVar`-backed `AppScope` / `RequestScope`, `Clock`, `Unit` (per-request `once` memoization) | stdlib |
| `config` | `laravel.config` | `Config` dataclasses (`App`, `Server`, `Database`, `Cache`, `Session`, `Queue`, `Redis`, `Mail`, `Filesystems`, `Broadcasting`, `Inertia`, `Search`, `Features`, `Workflow`, `SMS`, `Slack`, `Hashing`, `Log`, `Tracing`, `CORS`), `Env` with typed getters (`string`, `int`, `bool`, `duration`, `url`) collecting all parse errors at boot, `read_env()`, `read_testing_env()`, `root()` | `python-dotenv` |
| `log` | `laravel.log` | Structured logging wrapper over stdlib `logging` with context-bound attrs (`with_`, `without`, `value`, `attrs`), hidden job-propagated attrs (`with_hidden`, `hidden`, `without_hidden`), channels (`stderr`, `daily`, custom `LogHandler`), request ID injection | stdlib |
| `tracing` | `laravel.tracing` | `start(name, **attrs)` async context manager, OTLP exporter, automatic spans for HTTP, DB, Queue, Workflow, HTTP client | optional `[otel]` |

### 3.2 HTTP Kernel, Routing, Middleware, URLs, Cookies & Sessions

| Go Package | Python Module | Key APIs & Notes | Dependencies |
| --- | --- | --- | --- |
| `web` (incl. `web/renderer`) | `laravel.web` | ASGI 3.0 `Kernel`, `Request` (`path_value`, `path_int`, `full_url`, `root`, `host`, `hostname`, `is_secure`, `ip`, `is_`, `full_url_with_query`, `bearer_token`, `accepts`, `prefers`, `expects_json`, `validate`, `bind`, `query`, `file`, `session`, `user`, `on_finish`, `background`, `report`), `Response` builders (`text`, `html`, `json`, `created`, `no_content`, `redirect`, `redirect_route`, `back`, `view`, `file`, `download`, `disk_file`, `disk_download`, `stream`, `json_stream`, `event_stream` SSE, `fail`, `abort`, `abortf`), `Errors` customization, debug HTML error renderer | `python-multipart` |
| `routing` | `laravel.routing` | `Router`, HTTP verb methods (`get`, `post`, `put`, `patch`, `delete`, `options`, `any`, `match`), `redirect`, `view`, `inertia`, `group` (prefix, middleware, name prefix, domain, head metadata), `resource` / `singleton` (nested, per-action middleware), `fallback`, parameter constraints (`number`, `alpha`, `alpha_numeric`, `uuid`, `ulid`, `in_`, `matches`), route limits & timeouts, broadcast `Channels` | stdlib |
| `middleware` | `laravel.middleware` | `Middleware` protocol (`async def handle(r, next)`), `middleware_func`, default stacks: `TrustHosts`, `HandleCORS`, `SecurityHeaders`, `SpoofMethods`, `TrimStrings`, `ConvertEmptyStrings`, `EncryptCookies`, `StartSession`, `ValidateCSRFToken`, `PreventStaleDatabaseReads`, `CacheHeaders`, `ValidateSignature`, `Throttle`, `RequireFeature` | stdlib |
| `urls` | `laravel.urls` | `Generator`, `to()`, `route()`, `has()`, `signed_route()`, `temporary_signed_route()`, `temporary_signed_url()`, `verify()` | stdlib (`hmac`) |
| `cookie` | `laravel.cookie` | `new()`, `session()`, `forever()`, `forget()`, `encrypt()`, `decrypt()` | stdlib + `crypt` |
| `session` | `laravel.session` | `Session`, `Store` protocol, `MemoryStore`, `FileStore`, `DatabaseStore` (`create_table()`), Redis store (via `laravel.redis`), ID generation/validation, garbage collection, flash data, user session invalidation | stdlib / DB / Redis |

### 3.3 Security, Cryptography, Hashing, Authentication & Authorization

| Go Package | Python Module | Key APIs & Notes | Dependencies |
| --- | --- | --- | --- |
| `crypt` | `laravel.crypt` | `Encrypter` (AES-256-GCM authenticated encryption, key rotation via `APP_PREVIOUS_KEYS`), `generate_key()`, `encrypt_string()` / `decrypt_string()`, `encrypt()` / `decrypt()`, `Encrypted[T]` model column type | `cryptography` |
| `hash` | `laravel.hash` | `Hasher` (`argon2id` default, `bcrypt` verification/compat), `make()`, `check()`, `needs_rehash()`, `PasswordRule` | `argon2-cffi` |
| `auth` (incl. `auth/social`) | `laravel.auth` & `laravel.auth.social` | `Session[U]` middleware, stateless request guards, `Users[U]` protocol & `ModelUsers[U]`, `user()`, `check()`, `id()`, `with_user()`, `attempt()`, `validate()`, `login()`, `logout()`, `logout_other_devices()`, `check_password()`, `update_password()`, `Authenticate`, `RedirectIfAuthenticated`, `RequireVerifiedEmail`, `redirect_intended()` / `redirect_intended_route()`, password resets, email verification, typed policies (`Ability[U]`, `GuestAbility[U]`, `authorize()`, `allow()`, `deny()`, `deny_as_not_found()`, `deny_with_status()`), `auth.social` OAuth2 (`google`, `github`, `microsoft` + custom providers) | `httpx` (for social) |

### 3.4 Database, Schema, Migrations, ORM, Pagination, Factories, Seeding & Search

| Go Package | Python Module | Key APIs & Notes | Dependencies |
| --- | --- | --- | --- |
| `db` (incl. `mysql`, `postgres`, `sqlite`) | `laravel.db` (+ `postgres`, `sqlite`, `mysql`) | Async pool, `Driver` & `Dialect` protocols, read/write replica routing + sticky writes, nested transactions via savepoints, immutable `Query` builder (`table`, `select`, `where*`, `or_where*`, `where_in`, `where_null`, `where_between`, `where_exists`, `where_json`, `where_date`, full-text, vector similarity, joins, unions, `order_by`, `group_by`, `limit`, `offset`, `when`, `lock_for_update`, `insert`, `upsert`, `update`, `delete`, `chunk`, `cursor`, aggregates), raw `exec`/`select`/`select_one`/`cursor`, `JSON[T]`, `Vector`, `QueryListener`, typed DB errors (`NotFoundError`, `MultipleRowsError`, `UniqueViolationError`) | optional `[postgres]`, `[sqlite]`, `[mysql]` |
| `schema` | `laravel.schema` | `Blueprint`, `create()`, `alter()`, `rename()`, `drop()`, `drop_if_exists()`, `drop_all_tables()`, column types/modifiers/defaults/generated/vector columns, indexes (incl. PostgreSQL `online()` concurrent builds), foreign keys, check constraints, SQLite table-rebuild emulation, schema introspection (`has_table`, `has_column`, `tables`, `views`, `types`, `columns`, `indexes`, `foreign_keys`), `ensure_vector_extension()`, `without_foreign_key_constraints()`, `schema:dump` | uses `laravel.db` |
| `migrate` (root `migrate.go`) | `laravel.migrate` | Forward-only transactional `Migration` runner (`NoTransaction` opt-out), `migrations` table tracking, `migrate`, `migrate:fresh`, `migrate:status`, `make:migration`, schema dump loading on fresh DB, framework table helpers (`cache`, `feature`, `queue`, `session`, `workflow`) | uses `laravel.db` & `laravel.schema` |
| `model` | `laravel.model` | Stateless `@dataclass` ORM (no base class, no codegen, no session cache). Table/column inference + overrides (`table_name()`), `int` / UUIDv7 / ULID primary keys, `Annotated` metadata for `db` options (`default`, `ignore`, `column`, `uuid`, `ulid`) and relationships (`BelongsTo`, `HasOne`, `HasMany`, `BelongsToMany`, `HasOneOfMany`, `HasOneThrough`, `HasManyThrough`, `MorphTo`, `MorphMany`, `MorphToMany`, pivot models). `query(M)`, `find()`, `from_route()`, `create()`, `insert_many()`, `first_or_create()`, `upsert()`, `save()`, `update()`, `delete()`, `refresh()`, `replicate()`, `with_()`, `load()`, `with_count()`/`with_sum()`/`with_avg()`/`with_min()`/`with_max()`/`with_exists()`, `attach`/`detach`/`sync`/`toggle`, scopes, hooks, model events (`Created`, `Updated`, `Deleted`, `muted()`), `UniqueRule` / `ExistsRule` | uses `laravel.db` |
| `pagination` | `laravel.pagination` | `Paginator[T]`, `SimplePaginator[T]`, `CursorPaginator[T]`, `Cursor`, `ScrollMetadata` (for Inertia infinite scroll) | stdlib |
| `factory` | `laravel.factory` | `Factory[M]`, `new(M)`, states, sequences, related factories, seeded `Faker`, `unique()` | stdlib (or optional `faker`) |
| `seed` (root `seed.go`) | `laravel.seed` | `Seeder` protocol/dataclass, `db:seed` runner, package seeders before app seeders, model-event muting option | uses `laravel.db` |
| `search` (incl. `meilisearch`, `typesense`, `turbopuffer`) | `laravel.search` (+ `meilisearch`, `typesense`, `turbopuffer`) | `Engine` protocol, `Searchable` field metadata, `query(M, terms)` fluent builder, `database` full-text engine, `discard`, `meilisearch`/`typesense`/`turbopuffer` HTTP engines, semantic & hybrid vector search + `Embedder` protocol, automatic sync listener & queued sync (`SEARCH_QUEUE`), debouncing, `search:import`, `search:flush`, `search:index`, `search:delete-index` | `httpx` |

### 3.5 Validation

| Go Package | Python Module | Key APIs & Notes | Dependencies |
| --- | --- | --- | --- |
| `validation` (incl. `validation/rule`) | `laravel.validation` & `laravel.validation.rule` | `Sometimes[T]` sentinel (missing vs `None`), `@dataclass` form validation (`rules()` method or annotated field rules), optional Pydantic adapter, `validate(cls, data)` / `await r.validate(cls)`, nested dataclasses & lists (`contains`, `distinct`), conditional rules, custom messages & labels, custom sync/async rules, built-in rules (`required`, `min`, `max`, `between`, `size`, `string`, `integer`, `numeric`, `boolean`, `email`, `url`, `uuid`, `ulid`, `ip`, `date`, `after`, `before`, `in_`, `not_in`, `regex`, `confirmed`, `same`, `different`, `accepted`, `file`, `image`, `mimes`, `password`, `current_password`, `model.unique()`, `model.exists()`, `transform`, `bail`), error bags & old input flashing | stdlib |

### 3.6 Frontend, Templates, Vite, Head Metadata & Inertia

| Go Package | Python Module | Key APIs & Notes | Dependencies |
| --- | --- | --- | --- |
| `view` | `laravel.view` | Jinja2 async environment, dot-notation lookup (`posts.show`), package namespaces (`pkg::view`), app overrides (`resources/views/vendor/<ns>/`), `vendor:publish`, `vendor_asset()`, `share()`, custom functions, auto-reload in debug | `jinja2` |
| `vite` | `laravel.vite` | `Vite`, HMR dev server detection (`public/hot`), production `manifest.json` parsing & caching, `vite()` & `vite_react_refresh()` template helpers, CSP nonce (`with_csp_nonce()`, `csp_nonce()`) | stdlib |
| `head` (incl. `head/jsonld`) | `laravel.head` & `laravel.head.jsonld` | `Head`, `Config`, `Page`, `ThemeColor`, `Icon`, `Preload`, `Feed`, `Image`, `Link`, `Canonical`, `Paginator`, `apple_touch_icon()`, `rss()`, `atom()`, `canonical_url()`, `paginated()`, `error_page()`, JSON-LD schema helpers | stdlib |
| `inertia` | `laravel.inertia` | Full Inertia v3 protocol: `Middleware`, `render()`, `render_page()`, `location()`, `flash()`, `share()`, `encrypt_history()`, `clear_history()`, `preserve_fragment()`, `preserve_big_integers()`, `view_data()`, `without_ssr()`, `lazy()`, `always()`, `optional()`, `defer()`, `merge()`, `deep_merge()`, `scroll()`, `once()`, `live()`, SSR HTTP client, asset versioning, DevTools recorder, error pages | `httpx` (SSR) |

### 3.7 Redis, Caching, Rate Limiting, Storage & Feature Flags

| Go Package | Python Module | Key APIs & Notes | Dependencies |
| --- | --- | --- | --- |
| `redis` | `laravel.redis` | Named async Redis `Connections`, pipelining, Lua scripts, pub/sub, sorted sets, `RedisCacheStore`, `RedisSessionStore` | optional `[redis]` |
| `cache` | `laravel.cache` | `Store` / `ManyStore` / `PruningStore` protocols, `MemoryStore`, `FileStore`, `DatabaseStore`, `RedisCacheStore`, `FailoverStore`, `DiscardStore`, `get`/`many`/`pull`/`has`/`put`/`put_many`/`add`/`compare_and_swap`/`touch`/`increment`/`remember`/`flexible` (SWR)/`forget`/`flush`, per-request `memo()`, `AtomicLock` / `LockTimeoutError`, `cache:clear`, `cache:prune` | stdlib / DB / Redis |
| `rate` | `laravel.rate` | `Limit`, `Quota`, `TooManyAttemptsError`, `per_second()`, `per_minute()`, `per_hour()`, `per_day()`, `per()`, `attempt()`, `check()`, `hit()`, `clear()` | uses `laravel.cache` |
| `storage` | `laravel.storage` | `Disk`, `File`, `Metadata`, `SignedRequest`, `local` / `public` (served at `/storage`) / `s3` / `memory` fake drivers, `put`/`get`/`get_with_limit`/`json`/`read_stream`/`write_stream`/`exists`/`missing`/`delete`/`copy`/`move`/`copy_to_disk`/`move_to_disk`/`size`/`last_modified`/`mime_type`/`stat`/`files`/`all_files`/temporary signed URLs | stdlib / optional `[s3]` |
| `feature` | `laravel.feature` | `Scope`, `Global`, `Flag[S, V]`, `define()`, `active()`, `value()`, `activate()`, `activate_with()`, `deactivate()`, `forget()`, `all()`, `load()`, `for_everyone()`, `MemoryStore`, `DatabaseStore` (`create_table()`), `RequireFeature` middleware, `feature:purge` | uses `laravel.db` / `laravel.lottery` |

### 3.8 Events, Queues, Workflows, Scheduling, Tasks, Broadcasting, HTTP Client & Process

| Go Package | Python Module | Key APIs & Notes | Dependencies |
| --- | --- | --- | --- |
| `event` | `laravel.event` | `Dispatcher`, `listen(EventT)`, `listen_at_dispatch(EventT)`, sync & queued listeners, `dispatch()`, `muted()`, after-commit transaction awareness | stdlib |
| `queue` (incl. `redisqueue`, `sqsqueue`) | `laravel.queue` (+ `redis`, `sqs`) | `Queue`, `Driver` / `BulkPusher` / `Sizer` / `Failer` protocols, `sync`, `database`, `redis`, `sqs`, `discard`, job serialization (incl. model references), `dispatch()` / `dispatch_sync()` / `bulk()`, `on_connection`/`on_queue`/`delay`/`delay_until`/`on_group`/`deduplication_id`, retries/backoff/timeouts/max-exceptions, `release`/`delete`/`fail`, job middleware, `Chain`, `Batch` (`find_batch`/`cancel_batch`/`retry_batch`/`prune`), failed jobs table, worker with concurrency & graceful shutdown, CLI commands (`queue:work`, `queue:restart`, `queue:failed`, `queue:retry`, `queue:forget`, `queue:flush`, `queue:pause`, `queue:resume`, `queue:prune-batches`, `make:job`) | DB / Redis / optional `[s3]`/`httpx` |
| `workflow` | `laravel.workflow` | Durable replayable workflows on top of `queue`: `Run`, `step()` / `do()`, parallel steps, `sleep()`, `wait()` / `resume()`, typed tokens (`claim_token()`), resume URLs, `Inbox[T]`, `tries`/`backoff`/`timeout`/`fatal()`/`retry_after()`/`retry_at()`, `start()` (with dedup/attributes/purge), `MemoryStore`, `DatabaseStore` (5 tables via `create_tables()`), lifecycle events (`RunCompleted`, `RunFailed`, `RunCancelled`), CLI inspection & cancellation commands | uses `laravel.queue` & `laravel.db` |
| `schedule` | `laravel.schedule` | `Schedule`, `Task`, cron parser, fluent intervals (`every_minute`, `hourly`, `daily_at`, etc.), overlap locks, events (`TaskStarting`, `TaskFinished`, `TaskSkipped`, `TaskFailed`), `schedule:run`, `schedule:work`, `schedule:list` | uses `laravel.cache` & `laravel.queue` |
| `task` | `laravel.task` | `asyncio.TaskGroup`-based structured concurrency propagating `ContextVar` scope: `run()`, `both()`, `Group`, `map(items, concurrency, fn)`, `each()`, `first()`, `timeout()`, `sleep()`, `go()`, plus server `Ticks` (`RunOnShutdown`) | stdlib |
| `broadcast` (+ root `reverb.go`, `internal/reverb`) | `laravel.broadcast` & `laravel.reverb` | `Channel` (`public`, `private`, `presence`), `Event`, `Broadcaster`, `reverb`, `log`, `discard` connections, `/broadcasting/auth` authorization, `with_request_socket()` / `to_others()`, queued & immediate (`send_now()`), built-in local Reverb-compatible ASGI WebSocket server (`reverb:start`) | optional `[websockets]` / `uvicorn` |
| `httpclient` | `laravel.httpclient` | Fluent immutable `Client` wrapping `httpx.AsyncClient`: `get`/`post`/`put`/`patch`/`delete`, `get_json`/`post_json`/etc., `stream`, `base_url`, `url_parameters`, `header`/`accept_json`/`token`/`basic_auth`/`form`/`multipart`/`attach`, retries/timeouts, `ensure_successful()`, typed errors (`ConnectionError`, `StatusError`, `DecodeError`) | `httpx` |
| `process` | `laravel.process` | Async subprocess wrapper (`asyncio.create_subprocess_exec`/`shell`): `run()`, `shell()`, `start()`, `start_shell()`, `dir`, `timeout`, `idle_timeout`, `env`, `input`, `stdout`, `stderr`, `quietly`, `ensure_successful()`, `Result`, `ExitError`, `TimeoutError`, `StartError` | stdlib |

### 3.9 Communication

| Go Package | Python Module | Key APIs & Notes | Dependencies |
| --- | --- | --- | --- |
| `mail` (incl. `resend`, `ses`) | `laravel.mail` (+ `resend`, `ses`) | `Mailable`, `Email`, `Message`, `Address`, `Attachment` (`data`, `upload`, `file`, `disk`, `url`), `Transport` protocol, `log`, `smtp`, `resend`, `ses`, Jinja2/markdown mail views, `to()`/`send()`/`queue()`/`render()` | `httpx` / stdlib `smtplib` (async executor or `aiosmtplib`) |
| `notification` | `laravel.notification` | `Notification`, `Channel` / `new_channel()`, `Messages`, `Routes`, `send()`, `queue()`, `send_all()`, `queue_all()`, `on_connection`/`on_queue`/`delay` | uses `laravel.mail`, `sms`, `slack`, `queue` |
| `sms` | `laravel.sms` | `Texter`, `Message`, `Text`, `Sender` protocol, `log`, `telnyx`, `normalize()`, `to()`, `use()` | `httpx` |
| `slack` | `laravel.slack` | `Bot`, `Action`, `Interaction`, `Interactions` (signature verification), Block Kit builders (`Header`, `Section`, `Field`, `Divider`, `Image`, `Context`, `Actions`, `Button`, `Select`, `Overflow`), `authorize_url()`, `install()`, `escape()`, `markdownf()`, `mention()`, `link()`, `date()`, queued actions | `httpx` |

### 3.10 Utilities

| Go Package | Python Module | Key APIs & Notes | Dependencies |
| --- | --- | --- | --- |
| `str` | `laravel.str` | ~47 helpers: `ascii`, `random`, `password`, `uuid`, `uuid7`, `ulid`, `title`, `upper_first`, `lower_first`, `headline`, `snake`, `kebab`, `studly`, `camel`, `split_upper`, `slug`, `slug_with`, `squish`, `plural`, `singular`, masking, truncation, etc. | stdlib |
| `date` | `laravel.date` | Clock-aware `now()`, calendar `Date`, `is_past`, `is_future`, `is_today`, `is_tomorrow`, `is_yesterday`, `is_weekend`, `is_weekday`, `is_same_day`, `is_between`, `start_of_day`, `end_of_day`, `start_of_week`, `first_of_month`, `last_of_month`, `add_months`, `add_years`, `diff_in_days`, `diff_in_months`, `of`, `parse` | stdlib |
| `number` | `laravel.number` | `format`, `currency`, `cents`, `file_size`, `abbreviate`, `percentage`, `ordinal` | stdlib |
| `numeric` | `laravel.numeric` | `Decimal` helpers (`parse`, `from_int`, exact DB/JSON serialization) | stdlib `decimal` |
| `lottery` | `laravel.lottery` | `Lottery`, `odds()`, `always_win()`, `always_lose()`, `fix()` | stdlib |
| `inspiring` | `laravel.inspiring` | Sample quotes utility used by starter `inspire` command | stdlib |

### 3.11 Console & Testing Fakes

| Go Package | Python Module | Key APIs & Notes | Dependencies |
| --- | --- | --- | --- |
| `console` | `laravel.console` | `Console`, `Command` protocol, `Argument`, flag/option parsing, styled output, interactive prompts/menus/validation/search/multiline, progress bars & spinners, shutdown signals, all built-in commands (`help`, `list`, `serve`, `reverb:start`, `route:list`, `key:generate`, `cache:clear`, `cache:prune`, `migrate`, `migrate:fresh`, `migrate:status`, `schema:dump`, `db:seed`, `make:migration`, `make:command`, `make:job`, `vendor:publish`, `feature:purge`, `search:import`, `search:flush`, `search:index`, `search:delete-index`, plus `queue:*`, `schedule:*`, `workflow:*`) | `rich` |
| `laraveltest` | `laravel.testing` | `TestClient`, `env()`, `config()`, `refresh_database`, `seed_once`, `fake_disk()`, `queue()`, `lottery()`, `travel()`, `command()` (`answer()`, `signal()`), `context()` | `pytest` (optional integration) |
| `webtest` | `laravel.testing.web` | Fluent HTTP `Response` assertions (status, redirect, header, download, content, validation, JSON path, Inertia props, view, head metadata), `fake_file()`, `fake_image()` | stdlib |
| `broadcasttest` | `laravel.testing.broadcast` | `BroadcastFake` (assert sent / not sent / channel / payload) | stdlib |
| `eventtest` | `laravel.testing.event` | `EventFake` (assert dispatched / count / predicate / not dispatched) | stdlib |
| `httpclienttest` | `laravel.testing.http` | `HttpFake` (URL patterns, canned/callback responses, assert sent / count / sequence) | `httpx` |
| `mailtest` | `laravel.testing.mail` | `MailFake` (assert sent / queued / recipients / subject / content) | stdlib |
| `notificationtest` | `laravel.testing.notification` | `NotificationFake` (assert sent / queued / channel / notifiable) | stdlib |
| `processtest` | `laravel.testing.process` | `ProcessFake` (command matchers, canned results, assert ran) | stdlib |
| `queuetest` | `laravel.testing.queue` | `QueueFake` (assert pushed / delayed / on_queue / chain / batch / not pushed) | stdlib |
| `slacktest` | `laravel.testing.slack` | `SlackFake` | stdlib |
| `smstest` | `laravel.testing.sms` | `SmsFake` | stdlib |
| `workflowtest` | `laravel.testing.workflow` | `WorkflowFake` + deterministic replay/sleep/wait/resume test runner | stdlib |

---

## 4. Phased Implementation Roadmap (Phases 0–8)

Every phase delivers a working, tested vertical slice with explicit exit criteria before moving on.

### Phase 0 — Workspace Skeleton, Tooling & CI Foundation
- **Deliverables**:
  - `uv` workspace `pyproject.toml` covering `packages/laravel-py` and `starter/` (plus placeholder `docs/` and `AGENTS.md`).
  - Configure `ruff` (line length 100, Python 3.12 target, strict lint rules), `ty` typechecker, `pytest` + `pytest-asyncio` + `pytest-xdist`.
  - GitHub Actions workflow running `ruff check`, `ruff format --check`, `ty check`, and `pytest`.
- **Exit criteria**: `uv run ruff check`, `uv run ty check`, and `uv run pytest` all pass cleanly on the skeleton workspace.

### Phase 1 — Core Runtime, Config, HTTP Kernel, Routing & Testing Core
- **Packages**: `laravel._internal.scope`, `laravel.config`, `laravel.log`, `laravel.web`, `laravel.routing`, `laravel.urls`, `laravel.cookie`, `laravel.crypt`, `laravel.middleware` (global stack: `TrustHosts`, `HandleCORS`, `SecurityHeaders`, `SpoofMethods`, `TrimStrings`, `ConvertEmptyStrings`, `CacheHeaders`, `ValidateSignature`), `laravel` (`App`, `Options`, `Registrar`, `Package`, `once`/`once_for`, `background`, startup error aggregation), `laravel.console` (core CLI + `help`, `list`, `serve`, `route:list`, `key:generate`), `laravel.testing` + `laravel.testing.web` (`TestClient`, HTTP/JSON/header/cookie/redirect assertions, clock `travel`).
- **Exit criteria**: Minimal ASGI app serves routes, groups, resources, named & signed URLs, streaming/SSE, debug & prod error pages, and custom packages; parallel isolated `TestClient` suite passes with zero global state leakage.

### Phase 2 — Database Engine, Schema Builder, Forward-Only Migrations & Stateless ORM
- **Packages**: `laravel.db` (`sqlite` and `postgres` drivers first, `mysql` next; immutable `Query` builder, nested savepoint transactions, read/write replicas + sticky writes, `JSON`/`Vector`, `QueryListener`), `laravel.schema` (`Blueprint`, DDL compiler + SQLite table-rebuild emulation, introspection, `schema:dump`), `laravel.migrate` (`migrate`, `migrate:fresh`, `migrate:status`, `make:migration`), `laravel.model` (stateless `@dataclass` ORM, int/UUIDv7/ULID PKs, all relationship types incl. polymorphic & pivot models, eager loading, aggregates, hooks, events, route model binding), `laravel.pagination`, `laravel.factory`, `laravel.seed` (`db:seed`), `laravel.str`, `laravel.date`, `laravel.number`, `laravel.numeric`, `laravel.testing` (`RefreshDatabase` + DB assertions).
- **Exit criteria**: Full CRUD, relationship, migration, schema-rebuild, replica/sticky-write, pagination, factory, and seeder test suites pass identically on SQLite in-memory and PostgreSQL.

### Phase 3 — Validation, Sessions, Cache, Auth & Authorization
- **Packages**: `laravel.validation` + `laravel.validation.rule` (all core rules, `Sometimes[T]`, async DB `Unique`/`Exists`, file/image rules, custom rules, error bags, old input flashing, optional Pydantic adapter), `laravel.session` (`memory`, `file`, `database`, `redis` + `StartSession`, `ValidateCSRFToken`, `EncryptCookies`), `laravel.cache` (`memory`, `file`, `database`, `redis`, `failover`, `discard`, `memo`, `flexible`, atomic locks, `cache:clear`, `cache:prune`), `laravel.rate` (`Throttle` middleware), `laravel.hash`, `laravel.auth` (`Session[U]`, stateless guards, `ModelUsers`, custom providers, login/logout/remember/password-reset/email-verification, typed `Ability` policies, `auth.social` OAuth2).
- **Exit criteria**: End-to-end authenticated CRUD, session rotation, CSRF enforcement, rate limiting, password reset, email verification, OAuth2 callback flow, and policy authorization tests pass.

### Phase 4 — Views, Vite, Head Metadata, Inertia v3 & Starter Application
- **Packages**: `laravel.view` (Jinja2 + namespaces + overrides + `vendor:publish`), `laravel.vite` (HMR dev server + manifest + CSP nonce), `laravel.head` (+ `jsonld`), `laravel.inertia` (full Inertia v3 protocol: deferred/optional/always/merge/deep_merge/scroll/once/live props, flash, history encryption, SSR, DevTools, error pages, `assert_inertia` assertions).
- **Starter app (`starter/`)**: Mirror `/home/anto/Repos/laravel-go` (`bootstrap/app.py`, `routes/`, `handlers/welcome/`, `models/user.py`, `services/services.py`, `database/`, `commands/`, `events/`, `listeners/`, `jobs/`, `resources/` React + TypeScript + Tailwind + Inertia v3 + Vite, `tests/`, `.agents/skills/`).
- **CLI scaffolder**: `laravel new <app>`.
- **Exit criteria**: Starter app boots via `laravel serve` + Vite, renders Welcome & Error Inertia pages in a real browser (Playwright verified), and passes its own feature test suite.

### Phase 5 — Events, Queues, Scheduler, Concurrency Tasks & Durable Workflows
- **Packages**: `laravel.event` (+ `event_fake`), `laravel.task` (`run`, `both`, `Group`, `map`, `each`, `first`, `timeout`, `go`, `sleep`, `Ticks`), `laravel.queue` (`sync`, `database`, `redis`, `sqs`, `discard`, worker loop with concurrency & graceful shutdown, retries/backoff/timeouts, debouncing, job middleware, chains, batches, failed jobs, model refs, `queue:*` commands, `make:job`, `queue_fake`), `laravel.schedule` (cron, fluent intervals, overlap locks, `schedule:run`/`schedule:work`/`schedule:list`), `laravel.workflow` (durable replayable runs, steps, parallel steps, sleep, wait/resume/tokens/inboxes, `database`/`memory` stores, `workflow:*` commands, `workflow_fake`).
- **Exit criteria**: Multi-step durable workflow survives simulated worker restarts, suspends cleanly on sleep/wait without tying up a worker, resumes via typed token/URL, and completes identically on `memory` and `database` stores.

### Phase 6 — Storage, HTTP Client, Process, Mail, Notifications, SMS & Slack
- **Packages**: `laravel.storage` (`local`/`public`/`s3`/signed URLs + `storage_fake`), `laravel.httpclient` (fluent `httpx` wrapper + retries/pools + `http_fake`), `laravel.process` (async subprocess + `process_fake`), `laravel.mail` (`log`/`smtp`/`resend`/`ses` + markdown views + queueing + `mail_fake`), `laravel.notification` (multi-channel + `notification_fake`), `laravel.sms` (`log`/`telnyx` + `sms_fake`), `laravel.slack` (Block Kit + signed interactive actions + `slack_fake`).
- **Exit criteria**: Every subsystem passes end-to-end integration tests with local fakes/containers (e.g., Mailpit/SMTP, Moto/S3) and exposes complete test-fake APIs.

### Phase 7 — Broadcasting (Reverb), Feature Flags, Search & Tracing
- **Packages**: `laravel.broadcast` + `laravel.reverb` (built-in local ASGI WebSocket server via `reverb:start`, public/private/presence channels, `/broadcasting/auth`, `to_others`, Echo & Inertia Live Props integration, `broadcast_fake`), `laravel.feature` (scoped persistent flags + `laravel.lottery` + `RequireFeature` + `feature:purge`), `laravel.search` (`database` full-text + `pgvector` semantic/hybrid + `meilisearch`/`typesense`/`turbopuffer` + `search:*` commands), `laravel.tracing` (OpenTelemetry auto-instrumentation across HTTP, DB, Queue, Workflow, HTTP client).
- **Exit criteria**: Live WebSocket broadcast reaches a browser/Echo client via `reverb:start`; full-text/semantic search and scoped feature flags pass integration tests.

### Phase 8 — Complete Bundled Docs, Agent Skills, Benchmarks & v0.1.0 Release Polish
- **Deliverables**:
  - Complete version-matched Markdown documentation (`packages/laravel-py/src/laravel/docs/*.md`, mirroring the 70+ guides in `laravel-go-framework/docs/`) bundled inside the published wheel.
  - Starter `.agents/skills/*` (`writing-laravel-py-apps`, `database-and-models`, `validation-and-input`, `auth-and-authorization`, `queues-and-workflows`, `testing-laravel-py-apps`, `inertia-frontend`, `upgrading-laravel-py`).
  - Hot-path benchmarks (ASGI request overhead, router dispatch, ORM query/hydration overhead).
  - Full cross-database CI matrix (SQLite, PostgreSQL, MySQL, Redis), security audit, and `v0.1.0` release packaging.

---

## 5. Verification & Quality Strategy

- **Unit & Integration Tests**: Parallelized with `pytest` + `pytest-xdist` (`pytest-asyncio` in strict mode). Cross-database suites run against SQLite in-memory by default and PostgreSQL/MySQL/Redis in integration CI.
- **Static Checks**: `ruff check`, `ruff format --check`, and `ty check` enforced on every phase and CI run.
- **Browser / End-to-End Verification**: Starter app verified in a real browser via Playwright (Inertia v3 navigation, Vite HMR/build, CSRF, auth flows, WebSockets/Reverb, error pages).
- **Architecture Hygiene**: Keep source files focused and under ~300 lines, enforce zero global state via parallel multi-app tests, and never leave subsystem fakes behind implementation.
