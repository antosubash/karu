# Structure and Configuration

## Application Container: `App`, `Options`, and `Routes`

A Karu application is constructed from an immutable `Options` dataclass passed to `App(options)` or `karu.run(options)`:

```python
from karu import App, Options, Routes, run
from karu.config import Config, Env
from karu.routing import Router


def configure(cfg: Config, env: Env) -> Config:
    return cfg


def web_routes(r: Router) -> None:
    r.view("/", "welcome")


options = Options(
    configure=configure,
    routes=Routes(web=web_routes, api=None, bare=None, api_prefix="/api", health="/up"),
)
app = App(options)
```

Key `Options` fields (`karu.options.Options`):

- Core: `config`, `configure`, `env`, `base_path`, `packages`, `routes`, `middleware`, `commands`, `services`, `register`, `tracer` (`TelemetryTracer | OTelConfig | None`), `metrics` (`MetricsConfig | None`), `cors`, `errors`, `openapi` (`OpenAPIConfig | None`).
- Logging: `logger`, `log_handler` (single handler or sequence), `log_secret_keys`, `log_extra_processors`.
- Data: `db`, `db_password`, `query_listeners`, `migrations`, `schema_dump`, `seeders`.
- Async: `listeners`, `jobs`, `ticks`, `schedule`, `queue_connections`, `workflows`, `workflow_store` (`WorkflowStore | Callable[[App], WorkflowStore] | None`).
- Security & State: `redis_urls`, `cache_stores` (`Mapping[str, Any] | Callable[[App], Mapping[str, Any]] | Callable[[], Mapping[str, Any]] | None`), `session_store`, `users`, `social_providers`, `password_rule`.
- Frontend: `head` (`HeadConfig | Callable[[Config], HeadConfig]`), `inertia_version`, `inertia_ssr`, `views_path`, `public_path`, `configure_views`, `locales_path` (see [Localization](localization.md)).
- Integrations: `disks`, `mailers`, `http_client` (yours to close), `features`, `feature_store` (`FeatureStore | Callable[[App], FeatureStore] | None`), `notification_channels`, `search_engine` (`SearchEngine | Callable[[App], SearchEngine] | None`), `searchable_models`, `ai_model` (a name, a Pydantic AI model, or `Callable[[App], ...]`), `ai_conversation_store` (`ConversationStore | Callable[[App], ConversationStore] | None`).

**Where `.env` comes from.** With `env=None`, `App` reads `<base_path>/.env` (overlaid with `os.environ`). `base_path` defaults to `find_root()` from the current directory, but `karu.run()` sets it to the entry script's project (the nearest directory with a `pyproject.toml` or `.env` above `main.py`), so `python path/to/app/main.py migrate` from cron or another directory uses the app's `.env`, not the caller's. Scaffolded apps pass `base_path=APP_ROOT` explicitly. Relative SQLite paths in `DB_URL` (including the default `storage/karu.db`) resolve against the same root. `Env.dotenv_path` records the file that was loaded (`None` when none was), and `python main.py info` prints it together with the database URL (password masked) and the cache/queue/session drivers.

`Routes` configures the three route stacks plus liveness and readiness probes:

- `web`: session/browser routes.
- `api`: prefixed by `api_prefix` (default `"/api"`).
- `bare`: routes without web/api stack middleware.
- `health`: liveness probe path, default `"/up"` (set `None` to disable).
- `ready`: opt-in readiness probe path (default `None`; e.g. `"/ready"` checks DB/Redis and returns `503` during graceful shutdown).

## Application layout

`karu new` and the starter app give each kind of code one place inside the `app` package:

| Path | What it holds |
| --- | --- |
| `app/bootstrap.py` | `create_options()`, which lists everything the app runs |
| `app/routes/` | `web.py`, `api.py` and `channels.py`, each with a `register` function |
| `app/handlers/` | One module per resource, with `index`, `create`, `store`, `show`, `edit`, `update` and `destroy` |
| `app/models/` | Models, with their policies |
| `app/roles.py` | In an app with [teams](validation-and-security.md#teams-karu-teams): its roles and what they allow |
| `app/services.py` | The app's own clients, built once at startup by `Services.build(env)` and read with `services()` |
| `app/commands/` | Console commands, listed in `COMMANDS`, and the schedule in `schedule.py` |
| `app/jobs/`, `app/events/`, `app/listeners/` | Queued jobs (`JOBS`), events, and listeners (`LISTENERS`) |
| `app/database/` | `migrations/` (`MIGRATIONS`), `seeders/` (`SEEDERS`), `factories/`, and schema dumps in `schema/` |
| `app/actions/` | Steps that several callers need, one async function per file |
| `tests/` | The shared `client` fixture in `conftest.py`, tests in `feature/`, and `test_standards.py` |

Nothing is discovered by scanning folders: a command, job, listener, seeder or migration runs only when its tuple lists it. `make:command`, `make:job`, `make:listener`, `make:seeder`, `make:workflow` and `make:migration` add it for you. Add packages such as `app/mails/`, `app/notifications/` or `app/workflows/` when you need them.

Every kind of file has one standard shape. The `building-modules` skill in `.agents/skills/` describes it, with one complete example, and the test in `tests/test_standards.py` checks it with [`contract_app_structure`](testing.md#an-apps-own-structure).

## Modular Packages: `Package`, `Registrar`, and `builder`

A package brings a feature to more than one app. The `building-packages` skill in `.agents/skills/` has its standard shape and one complete example, `make:package <name>` starts a new one, and [`contract_package`](testing.md#a-packages-own-structure) checks it. The class implements `Package` and receives a `Registrar` (`karu.package`), which can register all of this:

```python
from karu import Package, Registrar, builder


class BillingPackage:
    def register(self, r: Registrar) -> None:
        r.api(lambda router: router.get("/billing", billing_index))
        r.commands(SyncInvoicesCommand())
        r.migrations(billing_0001_create_invoices)
        r.seeders(BillingSeeder)
        r.listen(InvoicePaid, send_receipt, after_commit=True)
        r.jobs(ChargeCardJob)
        r.ticks(metrics_tick)
        r.schedule(register_billing_schedule)
        r.queue_connection("billing", billing_driver)
        r.query_listeners(log_slow_query)
        r.log_handler(forward_log)
        r.errors(billing_errors)
        r.views("billing", "path/to/views")
        r.vendor_assets("billing", "path/to/assets")
        r.translations("path/to/locales")
        r.disk("billing.invoices", invoices_disk)
        r.mailer("billing", smtp_transport)
        r.notification_channel("billing.pager", pager_channel)
        r.searchable(Invoice)
        r.workflow(OnboardingWorkflow)
        r.rate_limiter("billing-api", lambda req: Limit.per_minute(60, key=req.ip))
        r.feature("billing-v2", lambda user: bool(getattr(user, "is_beta", False)))
        r.channel("private-billing.invoices.{id}", can_view_invoice)
        r.on_startup(warm_billing_caches)
        r.on_shutdown(close_billing_resources)
        r.services(builder(r, BillingService))
```

A package can add another with `r.packages(...)`. Only the first package of each type runs. Add one that is only there in case the app has none with `r.packages(PagesPackage(), fallback=True)`: the app's own, listed earlier, takes its place. If the app's comes later and differs, the app doesn't start, because its settings would be ignored. The same goes for one that a package adds without `fallback=True` after another's fallback. In other cases the first one wins without a word: two of one type in your own list, or two packages that each add one without `fallback=True`.

All errors raised during `configure`, `packages`, `register`, middleware setup, route validation, and boot checks are aggregated into a single `karu.StartupError`. That includes environment parse errors raised by typed `Env` getters (`r.env.int_("WORKERS", 4)` with `WORKERS=four`) inside packages and `register`. Env errors are deduplicated (the same bad variable read twice is listed once) and prefixed with the declaring package (`[Package LedgerPackage] Invalid integer for LEDGER_PSP_RATE: 'abc'`).

`StartupError` is an `ExceptionGroup`, so `except*` can handle one kind of error and a full traceback shows each of them; `errors` is the same tuple as `exceptions`. A subclass with its own arguments must override `__new__`, as for any `ExceptionGroup`. It accepts a message, a single exception or a non-empty sequence: `raise StartupError("LEDGER_PSP_URL is not set")`. `karu.run(options)` prints a StartupError as a clean message on stderr (exit status `1`, no traceback); pass `--traceback` or set `KARU_TRACEBACK=1` to see the full traceback. Any other error of a command prints its traceback with secrets redacted, and the status is `1` too. If `sys.excepthook` was replaced, as an error tracker does, `karu.run()` raises the error instead.

### Env access

`Env` getters: `string(key, default="")` (a blank value gives the default, as for the other typed getters), `choice(key, default, choices)` (records a startup error for any other value), `get(key, default=None) -> str | None` (raw, unset → `None`), `require(key) -> str` (records a startup error when unset/blank), `int_`, `float_`, `bool_`, `duration`, `list_`, `secret`, `has`, `as_dict`. Inside `register`, `r.env` is the same `Env`; `r.env.report("message")` records your own attributed, deduplicated startup error.

`SecretStr` is public as `karu.SecretStr` (also `karu.config.SecretStr`).

### Registrar problems and hooks

- `registrar.problems` is the `list[Exception]` collected during registration (bad package, duplicate rate limiter, invalid view namespace, non-callable hook...). Append your own with `r.problems.append(exc)` to fail startup with the rest; the app drains it into the `StartupError`.
- `r.on_startup(fn)` — sync or async, run in registration order inside an app `UnitScope` during lifespan/`async with app` startup, before ticks start and before the server accepts traffic or `queue:work` begins. Console commands run them too (a one-off command that dispatches a batch needs the callbacks you register there), except the schema/introspection built-ins — `migrate`, `migrate:fresh`, `migrate:status`, `migrate:check`, `make:migration`, `make:job`, `schema:dump`, `route:list`, `openapi:export`, `event:list`, `schedule:list`, `vendor:publish`, `i18n:extract`, `i18n:check` — which skip the startup hooks (and the matching `on_shutdown` hooks) so a hook may touch tables `migrate` has not created yet. Set `with_startup_hooks = False` (or `(ctx) -> bool`) on a custom command to opt out the same way. `async with app` and `TestClient` always run them. A raising hook aborts startup with a `StartupError` (the app is shut back down).
- `r.on_shutdown(fn)` — sync or async, run in LIFO order inside an app `UnitScope` on every stop. Hooks stay registered across lifespan restarts (start -> stop -> start -> stop runs them twice). If startup fails before it reaches a package's `on_startup` hooks, the shutdown hooks that package registered after them are skipped. Shutdown hooks registered before any `on_startup`, or in `Options.register`, always run. A package whose startup hook failed still runs its shutdown hooks, so write them to cope with a half-finished start.
- `r.channel(pattern, fn)` — registers a broadcast channel authorizer on this App's hub (`app.reverb.authorize`); see Realtime in [HTTP and Routing](http-and-routing.md).
- `r.rate_limiter(name, fn)` — registers a named limiter on `app.rate_limiter` for `Throttle.named(name)`; duplicate names fail startup.
- `r.errors(Errors(ignore=..., report=..., render=...))` — composes with `Options(errors=...)` and other packages: all `report` hooks run isolated, and `render` hooks run app-first then packages in registration order until one returns a `Response`.

## Several server workers

`python main.py serve` runs one process. For several, start uvicorn with the `create_app()` factory in `app/bootstrap.py`, and set `WEB_CONCURRENCY` so uvicorn and Karu's startup checks agree on the number:

```bash
WEB_CONCURRENCY=4 uv run uvicorn app.bootstrap:create_app --factory --no-proxy-headers --no-access-log \
    --host 0.0.0.0 --port 8000 --timeout-graceful-shutdown 30
```

If the app broadcasts, set `BROADCAST_DRIVER=redis` and `REDIS_URL` too: the default `local` driver only reaches sockets in its own process. With more than one worker, startup stops when you chose `local` or registered a channel, and otherwise a broadcast or a web socket raises until a driver is named. Set `CACHE_DRIVER=redis` or `database` as well: rate limits, login throttling included, are counted in the cache, and with the default `memory` driver each worker counts on its own, so the real limit is multiplied by the number of workers.

uvicorn doesn't read `SERVER_HOST`, `SERVER_PORT` or `SERVER_SHUTDOWN_TIMEOUT`, so pass them. Without the timeout, an open event stream can keep a worker from stopping. `--no-access-log` keeps tokens in URLs out of the logs; Karu has its own access log (`LOG_ACCESS_LEVEL`). `--no-proxy-headers` leaves `X-Forwarded-*` to Karu's `TRUSTED_PROXIES`. With an app made before `create_app()` existed, add it: `def create_app() -> App: return App(create_options())`.

## Standard library logging

Records sent through Python's `logging`, by Karu, your app or a library, go to the app logger with a `logger` field when the process runs the app: any `main.py` command, or an ASGI server. The `karu` and `app` loggers follow `LOG_LEVEL`; other loggers keep Python's default, `WARNING`, because some libraries write full URLs at `INFO`. To see one, call `logging.getLogger("httpx2").setLevel("INFO")`. Karu leaves logging alone if you configured it yourself before `karu.run()` or the server starts (the root logger has a handler) or passed `Options(logger=...)`. Later than that, for example in a command, `logging.basicConfig()` does nothing unless you pass `force=True`, because the root logger already has Karu's handler. If your own `log_handler` copies events to a stdlib logger, set `propagate = False` on that logger so they don't come back a second time.

## `App` Lifecycle & Runtime Accessors

- Ticks only run in processes that serve or work: the ASGI lifespan (`serve`/uvicorn), `queue:work` (unless `--once`/`--stop-when-empty`), `schedule:work`, and commands that set `with_ticks = True` (or define `with_ticks(ctx) -> bool`). `Tick(..., processes=("schedule",))` places a tick in only some of those process kinds (`serve`, `queue`, `schedule`, or a command's `tick_process`); the default runs it in all. One-off commands (`migrate`, `schedule:run`, `route:list`), `async with app` and `TestClient` never start ticks; in tests run one with `await client.tick("name")` / `await app.run_tick("name")`.
- `app.scope(with_finish=True)` enters a `UnitScope` outside HTTP (e.g. scripts/tests). Anything that needs the "current app" — `karu.require_app()`, `karu.db.current()`, `db.session()`, query helpers, `redirect_route`, `view()`, `dispatch`/`mail.send` — raises `ScopeError` outside a request/command/job/scope; the fix is `async with app.scope(): ...` (or `client.scope()` in tests), or an explicit `db=` argument where the helper accepts one. Scopes are NOT inherited by ticks' child tasks you spawn yourself, nor by `on_shutdown` hooks run outside `app.close()`.
- `app.ticks` is a read-only tuple of the registered `Tick` definitions (Options + packages); use `[t.name for t in app.ticks]` to list them and `await app.run_tick(name)` to run one.
- `app.background(fn)` / `await app.wait_background(timeout=None)` manage tracked background tasks (`wait_background` also awaits `cache.flexible()` stale-while-revalidate refreshes).
- `await app.close()` shuts down pools, ticks, and resources cleanly.
- `app.set_clock(clock)` swaps the `Clock` (used by `TestClient.freeze_time()` / `travel()`).
- Test-fake swap methods: `app.swap_features(manager)`, `app.swap_notifications(manager)`, `app.swap_search(manager)`, `app.swap_workflows(manager)`.
- `app.services_of(cls)` (or top-level `services_of(cls)`) resolves registered services.
- `app.route_entries()` and `app.url_for(name, *params, **named)`.
- Runtime observability attributes: `app.metrics` (`MetricsRegistry | None`, set when `Options(metrics=MetricsConfig(...))` is enabled), `app.tracer` (`TelemetryTracer`).
- Lazy subsystem properties: `app.urls`, `app.db`, `app.redis`, `app.cache`, `app.hasher`, `app.rate_limiter`, `app.social`, `app.views`, `app.vendor_assets`, `app.vite`, `app.head_config`, `app.inertia`, `app.queue`, `app.schedule`, `app.storage`, `app.http`, `app.mail`, `app.features`, `app.notifications`, `app.push`, `app.search`, `app.workflows`, `app.reverb` (channel hub), `app.broadcaster`.
- Subsystem factory methods: `app.migrator()`, `app.seeder(mute_events=False)`.

## JSON encoding (`karu.jsonlib`)

`karu.jsonlib.dumps(obj) -> str`, `dumps_bytes(obj) -> bytes`, `loads(data)` and `html_safe_json_dumps(obj)` expose the framework encoder used by `web.json_response(...)`: models/dataclasses/Pydantic objects, `Decimal` (as string), `datetime`/`date`/`UUID`, omitted `MISSING` values, omitted `Hidden` entries (dropped across containers — dicts, lists, tuples, sets, dataclasses, and Pydantic models — refused as dict keys, and encoded as `null` at top level), and a fail-closed `TypeError` for `SecretStr` and `Encrypted` values. Use it for hand-rolled JSON (SSE payloads, Redis messages, logs) so output matches HTTP responses.

## Configuration (`karu.config`)

Karu never calls `load_dotenv()`. Read environment snapshots explicitly:

- `read_env(root: Path | None = None) -> Env` — reads `root/.env` (default root: `find_root()`); the loaded path is on `env.dotenv_path`.
- `read_testing_env(overrides: Mapping[str, str] | None = None, *, root: Path | None = None) -> Env` — defaults include `APP_ENV=testing`, `APP_DEBUG=true` (switched off when `overrides` set `APP_ENV=production` without `APP_DEBUG`) and a fixed non-secret `APP_KEY`.
- `find_root(start: Path | None = None) -> Path`
- `parse_duration(raw: str) -> float`
- `from_env(env: Env) -> Config`
- `default() -> Config`
- `current() -> Config` (active `UnitScope`'s `Config`)

`karu.config` re-exports all config dataclasses: `AIConfig`, `AppConfig`, `BroadcastConfig`, `CORSConfig`, `CacheConfig`, `Config`, `DatabaseConfig`, `Env`, `FeaturesConfig`, `FilesystemsConfig`, `HashingConfig`, `InertiaConfig`, `LogConfig`, `MailConfig`, `MetricsEnvConfig`, `OpenAPIEnvConfig`, `QueueConfig`, `RedisConfig`, `SearchConfig`, `ServerConfig`, `SessionConfig`, `TracingConfig`, `ViewsConfig`, and `WorkflowConfig`. Top-level `karu` also exports `MetricsConfig`, `OpenAPIConfig`, and `OTelConfig`. See [CLI and Reference](cli-and-reference.md#environment-variables-reference) for the complete `.env` table and [Deployment and Observability](deployment-and-observability.md) for production process and telemetry configuration.

> Note: On `Config` (including inside `Options.configure(cfg, env)`), database settings live on `cfg.database` (`DatabaseConfig`), distinct from `Options.db` and `app.db`, which hold the runtime `DB` instance.

| Group | Key Env Vars (with defaults) |
| --- | --- |
| `app` | `APP_NAME` (`"Karu"`), `APP_ENV` (`"production"`), `APP_DEBUG` (`False`), `APP_URL` (`"http://localhost"`), `APP_KEY` (`""`), `APP_PREVIOUS_KEYS`, `APP_TIMEZONE` (`"UTC"`), `APP_LOCALE` (`"en"`, the [default language](localization.md)) |
| `server` | `SERVER_HOST` (`"127.0.0.1"`), `SERVER_PORT` (`8000`), `SERVER_BODY_TIMEOUT` (`60s`), `SERVER_SHUTDOWN_TIMEOUT` (`30s`), `TRUSTED_PROXIES` (`()` fail-closed — set explicit proxy IPs/CIDRs behind a reverse proxy), `SERVER_MAX_BODY_BYTES` (10 MiB), `SERVER_MAX_UPLOAD_BYTES` (50 MiB), `SERVER_WORKERS` (`1`, falls back to `WEB_CONCURRENCY`; the number of server processes, checked against the `local` broadcast driver; see [Several server workers](#several-server-workers)) |
| `cors` | `CORS_ALLOWED_ORIGINS`, `CORS_ALLOWED_ORIGIN_PATTERNS`, `CORS_ALLOWED_METHODS`, `CORS_ALLOWED_HEADERS`, `CORS_EXPOSED_HEADERS`, `CORS_ALLOW_CREDENTIALS` (`False`), `CORS_MAX_AGE` (`0`) |
| `log` | `LOG_CHANNEL` (`"stderr"`; `"stderr"`, `"daily"`, `"discard"`, `"null"`), `LOG_LEVEL` (`"INFO"`), `LOG_PATH` (`"storage/logs/karu.log"`; `daily` adds the UTC date, as in `karu-2026-07-01.log`), `LOG_DAYS` (`14`; daily files to keep, `0` keeps all), `LOG_FORMAT` (`""`; `"json"` or `"console"`), `LOG_ACCESS_LEVEL` (`""`, which logs each request at `info`; `"info"`, `"debug"` or `"off"`) |
| `tracing` | `TRACING_ENABLED` (`False`), `TRACING_SERVICE_NAME` (`"karu"`), `TRACING_ENDPOINT`, `TRACING_IGNORE_INCOMING_HEADERS` (`False`), `TRACING_SAMPLE_RATIO` (`1.0`; a request with a `traceparent` header follows its caller instead, so set `TRACING_IGNORE_INCOMING_HEADERS=true` when clients outside your system call the app), `TRACING_HEADERS` (comma-separated `key=value` OTLP headers) |
| `database` | `DB_URL` (`"sqlite+aiosqlite:///storage/karu.db"`; relative SQLite paths resolve against the app root), `DB_READ_URLS`, `DB_STICKY` (`True`), `DB_POOL_SIZE` (`5`), `DB_MAX_OVERFLOW` (`10`) |
| `cache` | `CACHE_DRIVER` (`"memory"`; supports `"memory"`, `"database"`, `"file"`, `"failover"`, `"discard"`, `"redis"`), `CACHE_PREFIX` (`"karu_cache"`), `CACHE_URL`, `CACHE_PATH` (`"<env.root>/storage/cache"` for `file`/`failover`) |
| `session` | `SESSION_DRIVER` (`"cookie"`), `SESSION_COOKIE` (`"karu_session"`), `SESSION_LIFETIME` (`7200s`), `SESSION_SECURE_COOKIE` (`True`), `SESSION_HTTP_ONLY` (`True`), `SESSION_SAME_SITE` (`"lax"`; `"lax"`, `"strict"`, `"none"`), `SESSION_DOMAIN`, `SESSION_PATH` (`"/"`, HTTP cookie `Path`), `SESSION_PREFIX` (`"karu_sess:"`, Redis key prefix for `SESSION_DRIVER=redis`), `SESSION_FILES_PATH` (`"<env.root>/storage/sessions"` for `file`) |
| `queue` | `QUEUE_DRIVER` (`"sync"`), `QUEUE_DEFAULT` (`"default"`), `QUEUE_RETRY_AFTER` (`90s`), `QUEUE_TIMEOUT` (`60s`), `QUEUE_PREFIX` (`"karu_q:"`; Redis key prefix, validated at boot) |
| `broadcast` | `BROADCAST_DRIVER` (`"local"`; `local`, `redis`, `log`, `null`; with `SERVER_WORKERS` > 1, `local` fails boot when you set it or register a channel, and otherwise refuses broadcasts and sockets), `BROADCAST_REDIS_CONNECTION` (`"default"`), `BROADCAST_PREFIX` (`"karu_broadcast"`, Redis pub/sub channel, validated for `redis`), `BROADCAST_OUTBOX_SIZE` (`1024` frames per socket before a 4008 slow-consumer close), `BROADCAST_QUEUE` / `BROADCAST_QUEUE_CONNECTION` (queue for `broadcast_queued` events; default queue settings), `BROADCAST_HISTORY` (`0` = off; messages kept per channel for `seq` numbers and `since_seq` resume), `BROADCAST_HISTORY_TTL` (`24h`; Redis history/counter expiry after the last publish), `BROADCAST_PRESENCE_TTL` (`30s`; a `redis` presence entry not re-beaten within this is reaped, e.g. a crashed node) / `BROADCAST_PRESENCE_HEARTBEAT` (`10s`; must be > 0 and below the TTL), `BROADCAST_ALLOWED_ORIGINS` (`""`; extra browser origins allowed to open WebSockets besides same-origin, `APP_URL` and `CORS_ALLOWED_ORIGINS`; `*` = any) |
| `redis` | `REDIS_URL` |
| `redis` pool | `REDIS_MAX_CONNECTIONS` (default 50), `REDIS_POOL_TIMEOUT` seconds (default 5) |
| `hashing` | `HASH_DRIVER` (`"argon2id"`; `"argon2id"`, `"bcrypt"`), `HASH_MAX_CONCURRENCY` (`4`), `HASH_TIME_COST` (`3`), `HASH_MEMORY_COST` (`65536`), `HASH_PARALLELISM` (`1`), `HASH_BCRYPT_ROUNDS` (`12`) |
| `views` | `VIEWS_PATH` (`"resources/views"`), `PUBLIC_PATH` (`"public"`) |
| `inertia` | `INERTIA_ROOT_VIEW` (`"app"`), `INERTIA_SSR_ENABLED` (`False`), `INERTIA_SSR_URL` (`"http://127.0.0.1:13714/render"`), `INERTIA_SSR_TIMEOUT` (`2s`), `INERTIA_DEVTOOLS_HOSTS`, `INERTIA_ENCRYPT_HISTORY` (unset: only the pages of signed-in users) |
| `filesystems` | `FILESYSTEM_DISK` (`"local"`), `STORAGE_LOCAL_ROOT` (`"storage/app"`), `STORAGE_PUBLIC_ROOT` (`"storage/app/public"`), `STORAGE_LOCAL_URL` and `STORAGE_PUBLIC_URL` (`"/storage"`; a path or a full URL), `STORAGE_PUBLIC_DRIVER` (`"local"`; `local`, `s3`), `S3_PUBLIC_PREFIX` (`"public"`), `STORAGE_PUBLIC_CACHE_CONTROL` (`"public, max-age=3600"`), `S3_BUCKET`, `S3_REGION` (`"us-east-1"`), `S3_ENDPOINT`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`, `S3_SESSION_TOKEN`, `S3_ALLOW_HTTP` (`False`), `S3_FORCE_PATH_STYLE` (optional bool), `S3_CONNECT_TIMEOUT` (`10s`), `S3_TIMEOUT` (`30s`) |
| `mail` | `MAIL_MAILER` (`"log"`), `MAIL_HOST` (`"127.0.0.1"`), `MAIL_PORT` (`587`), `MAIL_USERNAME`, `MAIL_PASSWORD`, `MAIL_USE_TLS` (`False`), `MAIL_START_TLS` (`True`), `MAIL_FROM_ADDRESS` (`"noreply@example.com"`), `MAIL_FROM_NAME` (the name of the brand, or `APP_NAME`) |
| `features` | `FEATURE_STORE` (`"memory"`; supports `"memory"`, `"database"`) |
| `search` | `SEARCH_DRIVER` (`"null"`), `SEARCH_QUEUE` |
| `workflow` | `WORKFLOW_STORE` (`"database"`, needs `workflows_migration()`; `"memory"` in tests and for runs you can lose), `WORKFLOW_QUEUE` |
| `ai` | `AI_MODEL` (`""`, e.g. `anthropic:claude-sonnet-5-6`), `AI_CONVERSATION_STORE` (`"database"`, needs `ai.conversations_migration()`; `"memory"` in tests), `AI_TRACE_CONTENT` (`False`), `AI_TIMEOUT` (`100.0` seconds for each request to a model; `0` for none) |
| `metrics` | `METRICS_ENABLED` (`False`), `METRICS_PATH` (`"/metrics"`), `METRICS_AUTH_TOKEN` (`""`) |
| `openapi` | `OPENAPI_ENABLED` (`False`), `OPENAPI_TITLE` (`""`), `OPENAPI_VERSION` (`"1.0.0"`), `OPENAPI_PATH` (`"/openapi.json"`), `OPENAPI_DOCS_PATH` (`"/docs"`), `OPENAPI_SCALAR_PATH` (`"/scalar"`) |

## Startup checks

The app checks its setup when it starts, so that a mistake is not first seen by a visitor.

It refuses to start when a setting needs a package that is not installed, such as `CACHE_DRIVER=redis` without `karu[redis]`. In production, a server or worker also refuses to start without `APP_KEY`, and without `DB_URL` when the app needs a database (see [Production Security Checklist](deployment-and-observability.md#production-security-checklist)). It warns, and carries on, about:

- a variable that is nearly the name of a setting, such as `QUEUE_DRVER`, and an `APP_ENV` such as `dev`, or a near miss of `local`, `testing`, `staging` or `production` (another name, such as `qa`, is fine)
- an empty `APP_KEY`, outside production
- metrics with several workers, because each process counts only its own requests
- outside `local` and `testing`: `SESSION_SECURE_COOKIE=false` and a mailer that delivers nothing
- in production: API documentation or metrics that anyone can read

The server, `queue:work` and `schedule:work` also warn when the database or Redis does not answer within a few seconds, when migrations have not run and when a database driver's table is missing. A new app therefore starts before its first `migrate`. With the `Routes(ready=...)` probe on, pending migrations answer `503`, so run `migrate` before new processes are expected to take traffic. None of these checks run when `APP_ENV=testing`.

## Structured Logging (`karu.log`)

Per-`App` `structlog` wrapper with copy-on-write scope attributes and automatic secret redaction (`SECRET_KEYS`, `REDACTED`, `scrub_processor`, `scrub_value`, `is_secret_key`, `is_refused_secret`). A key is secret when it is in `SECRET_KEYS` or ends in such a name (`db_password`, `github_token`). Dataclasses, Pydantic models and the text of other objects are redacted too. `Options(log_secret_keys=("pin_code",))` adds names of your own, which also cover longer ones such as `user_pin_code`, and which debug error pages hide as well.

In text, a value is redacted when its name comes before it, as in `api_key=x`, `password: x`, JSON, a query string, a header or `--password x`. An unquoted value ends at the first space, so log a passphrase with spaces as a field (`log.info("login", passphrase=value)`) and not inside a message.

The text of a Pydantic `ValidationError` keeps the field, the reason and the type of the input, but the input itself is redacted, whatever its name is. The same goes for the `input` of `error.errors()`. A key that the client chose, such as an extra field, is a field name and stays.

- Emit logs: `debug`, `info`, `warning`, `error`, `exception`, `logger`.
- Scope attributes: `with_`, `without`, `with_hidden`, `without_hidden`, `hidden`, `attrs`, `value`.
- Setup: `create_logger`, `wrap`, `LogHandler` (`Callable[[Any], Any]`, taking the wrapped structlog logger and returning a wrapped logger via `Options(log_handler=...)` or `r.log_handler(fn)`). To inspect or transform each log event dict instead, pass structlog processors `(logger, method_name, event_dict) -> event_dict` via `Options(log_extra_processors=...)` (they run after secret scrubbing and before rendering).

## Metrics and Tracing (`karu.metrics`, `karu.tracing`)

Both observability subsystems are strictly per-`App` with zero global state:

- **Prometheus `/metrics` (`karu.metrics`):** Opt in with `Options(metrics=MetricsConfig(path="/metrics", auth_token=...))`, or set `METRICS_ENABLED=true` (and optional `METRICS_PATH`, `METRICS_AUTH_TOKEN`) in `.env` when `Options.metrics` is omitted. Automatically tracks `karu_http_requests_total`, `karu_http_request_duration_seconds`, `karu_http_requests_in_flight`, DB pool gauges, queue job counts and depth, and stored failed jobs. A queue worker serves its own counts with `queue:work --metrics-port=9100`, see [Prometheus Metrics](deployment-and-observability.md#prometheus-metrics-karumetrics). Access `app.metrics` (`MetricsRegistry`) to register custom counters, gauges, and histograms.
- **Tracing (`karu.tracing`):** Pass `Options(tracer=OTelConfig(service_name="billing", otlp_endpoint="http://127.0.0.1:4318/v1/traces"))` (requires `karu[otel]`), or set `TRACING_ENABLED=true`, `TRACING_SERVICE_NAME`, and `TRACING_ENDPOINT` in `.env` for automatic `OTelTracer` setup when `Options.tracer` is omitted. The app shuts down a tracer it built from a config; a tracer object you pass is only flushed. `OTelTracer` redacts span names, attributes, exception messages and tracebacks as log lines are, with the names in `log_secret_keys` too. A tracer of your own gets them as they are, so redact them there with `karu.log.scrub_value`. In tests, pass `Options(tracer=RecordingTracer())`. Use `async with karu.tracing.start("op", key="val"):` for custom spans; HTTP, DB, `httpclient`, queue, and workflow spans are created automatically. `Kernel` extracts incoming W3C `traceparent` headers onto `UnitScope` unless `TRACING_IGNORE_INCOMING_HEADERS=true`, `karu.httpclient` propagates `traceparent` on outbound requests, and queued jobs continue the trace they were dispatched in.

## Encryption (`karu.crypt`)

HKDF-SHA256 key derivation + AES-256-GCM authenticated encryption with key rotation via `APP_PREVIOUS_KEYS`:

```python
from karu import crypt

ciphertext = crypt.encrypt_string("webhook-secret-value")
plaintext = crypt.decrypt_string(ciphertext)
```

- Key generation: `generate_key() -> str` (256-bit base64).
- Operations: `encrypt`, `decrypt`, `encrypt_string`, `decrypt_string`, `current()`, `Encrypter`.
- Wrappers: `Encrypted[T]` (redacted in logs/repr; raises `TypeError` in JSON) and `Hidden[T]` (redacted in logs/repr; omitted across JSON containers — dicts, lists, tuples, sets, dataclasses, and Pydantic models — refused as dict keys, and `null` at top level). Unwrap either wrapper with `.value` (unlike `SecretStr`, which unwraps with `.get_secret_value()`).
- Errors: `CryptError`, `DecryptError`, `InvalidPayloadError`, `MissingKeyError`.

## Utility Modules

| Module | Exports |
| --- | --- |
| `karu.dates` | `now`, `today`, `local`, `app_timezone`, `parse`, `start_of_day`, `end_of_day`, `add_days`, `add_hours`, `add_minutes`, `add_months`, `diff_in_days`, `diff_in_seconds`, `is_future`, `is_past`, `is_today` |
| `karu.strings` | `camel`, `snake`, `kebab`, `studly`, `slug`, `squish`, `limit`, `mask`, `plural`, `singular`, `random`, `password`, `is_match`, `resembles`, `ulid`, `uuid4`, `uuid7` |
| `karu.number` | `format`, `currency`, `cents`, `percentage`, `abbreviate`, `file_size`, `ordinal`, `clamp` |
| `karu.numeric` | `Decimal`, `from_db`, `from_int`, `parse`, `quantize`, `to_json_str`, `zero` |

`karu.strings.slug("Café au lait")` is `cafe-au-lait`, and by default a slug is ASCII, so text in Arabic or Hindi gives an empty one. `slug(text, allow_unicode=True)` keeps the letters and digits of every script (`من نحن` becomes `من-نحن`) and returns them in Unicode form NFC. Latin text gives the same slug either way.

## Per-Unit Helpers: `once`, `background`, and `on_finish`

Available from top-level `karu`:

```python
import karu


@karu.once_for
async def current_plan(org_id: int) -> str:
    return await fetch_plan(org_id)


async def trigger_audit(event_id: int) -> None:
    karu.background(lambda: write_audit_log(event_id))
    karu.on_finish(lambda: flush_request_buffer())
```

- `once(fn)` / `once_for(fn)`: memoize async zero-arg or single-key calls within the active `UnitScope`.
- `background(fn)`: register a background coroutine on the active app's `BackgroundGroup` (also exposed via `app.background(fn)`).
- `on_finish(fn)` / `on_finish_for(key, fn)`: register cleanup callbacks executed when the active `UnitScope` exits (e.g. closing resources or running post-response hooks).

## Redis connection pool

`app.redis.from_(name)` returns a `redis.asyncio.Redis` client on a `BlockingConnectionPool` capped at `REDIS_MAX_CONNECTIONS` (default 50). When every connection is busy, commands *wait* up to `REDIS_POOL_TIMEOUT` seconds (default 5) instead of failing like redis-py's default pool, then raise `karu.redis.RedisPoolTimeoutError` (a `KaruError` and a `redis.exceptions.ConnectionError`) naming the settings to raise. Non-positive or non-numeric values are collected as startup errors. Construct manually with `Connections(url_map, max_connections=..., pool_timeout=...)`. `add(name, url)` can replace a connection until it is first used; after that, `await remove(name)` first.
