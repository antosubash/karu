# CLI, Generators, Environment & Admin Reference

Quick lookup for every Karu CLI command, code generator, environment variable, and the companion packages `karu-admin`, `karu-pages`, `karu-content` and `karu-teams`.

## Standalone vs App CLI Commands

- **Standalone commands** work anywhere via `karu <cmd>` without an `App`.
- **App commands** require your application's `Options` and run via `uv run python main.py <cmd>` (inside a project folder, `karu <cmd>` forwards to `./main.py` or `$KARU_APP`).

### Global Command Options

Every command supports:

- `--help` / `-h` — show command usage and options.
- `--force` — skip interactive confirmation prompts (required in `production` without a TTY).
- `--isolated` / `--isolated=<code>` — acquire a cache lock so only one instance runs at a time (exits `0` or `<code>` if already locked).
- `--traceback` (or `KARU_TRACEBACK=1`) — print full Python tracebacks on `StartupError`.

### Standalone Commands (`karu ...`)

| Command | Arguments / Flags | Description |
| --- | --- | --- |
| `new` | `<name> [--dir=<path>] [--force] [--api \| --jinja] [--auth] [--admin] [--teams] [--db=sqlite\|postgres] [--redis] [--no-git] [--karu-source=<src>]` | Scaffold a new Karu application |
| `docs:search` | `<query...> [--limit=10]` | Search bundled version-matched Markdown documentation |
| `key:generate` | `[--show] [--env-file=<path>] [--force]` | Generate a 256-bit base64 `APP_KEY` |
| `agents:update` | `[--force]` | Update an app's `AGENTS.md` and agent skills after an [upgrade](getting-started.md#upgrading). An `AGENTS.md` you changed is kept, with the new text in `AGENTS.md.new` |
| `info` | — | Display framework version and app settings (`.env` path, masked DB URL, drivers, route count) |
| `list` | — | List all registered commands |
| `help` | `[command]` | Show help for all commands or one command |

### Core, Web, Cache, i18n, AI & Search App Commands

| Command | Arguments / Flags | Description |
| --- | --- | --- |
| `serve` | `[--host=<host>] [--port=<port>] [--reload]` | Run single-process Uvicorn HTTP server (`proxy_headers=False`) |
| `reverb:start` | `[--host=<host>] [--port=<port>] [--path=/ws] [--reload]` | Run standalone Reverb WebSocket server (default port `8080`) |
| `route:list` | `[--json] [-v\|--verbose]` | List compiled HTTP/WebSocket routes (`-v` prints middleware names) |
| `openapi:export` | `[-o\|--output=<path>] [--title=<t>] [--version=<v>]` | Export OpenAPI 3.1 JSON spec offline |
| `event:list` | — | List registered event listeners |
| `vendor:publish` | `[--namespace=<ns>] [--force]` | Publish package views and static assets into the app |
| `cache:clear` | `[store]` | Flush a cache store (default store if omitted) |
| `cache:prune` | `[store]` | Remove expired entries from a cache store |
| `feature:purge` | `[names...]` | Purge stored feature flag values and overrides |
| `feature:override` | `<name> <on\|off>` | Give every check of a flag one answer (needs `FEATURE_STORE=database`) |
| `feature:reset` | `<name>` | Remove the override of a flag |
| `i18n:extract` | `[locales...]` | Extract translatable strings into `locales/<locale>/LC_MESSAGES/*.po` |
| `i18n:check` | `[locales...]` | Fail if any translation is missing or has mismatched placeholders |
| `search:import` | `[index] [--chunk=<n>]` | Bulk-index registered searchable models |
| `search:flush` | `[index]` | Remove all documents from one or all search indexes |
| `search:status` | — | Display configured search engine and registered models |
| `ai:prune` | `--days=<n>` | Delete saved AI conversations older than `<n>` days *(registered when `karu[ai]` is installed)* |

### Database Commands (requires `karu[sqlite]` or `karu[postgres]`)

| Command | Arguments / Flags | Description |
| --- | --- | --- |
| `migrate` | — | Run pending forward-only migrations (with concurrency lock) |
| `migrate:status` | `[--json]` | Show applied and pending migrations |
| `migrate:check` | — | Detect legacy constraint or SQLite type issues that need a repair migration. It doesn't compare models with tables |
| `migrate:fresh` | `[--force]` | Drop all tables and re-run every migration |
| `schema:dump` | `[--stdout] [--output=<path>]` | Dump database DDL (`app/database/schema/schema.sql` by default) |
| `token:create` | `<name> --scope=<scope>... [--user=<id>] [--days=<n>]` | Create an [API token](validation-and-security.md#api-tokens) and print it once |
| `token:list` | — | List API tokens, without their secrets |
| `token:revoke` | `<id>` | Revoke an API token |
| `token:prune` | `--days=<n>` | Delete API tokens that expired at least `<n>` days ago |
| `db:seed` | `[--seeder=<name> \| --class=<name>] [--mute-events] [--force]` | Run registered database seeders |

### Queue, Workflow & Scheduler Commands

| Command | Arguments / Flags | Description |
| --- | --- | --- |
| `queue:work` | `[--queue=high,default] [--connection=<name>] [--concurrency=1] [--once] [--stop-when-empty] [--max-jobs=<n>] [--sleep=<sec>] [--shutdown-timeout=<sec>] [--quiet] [--metrics-port=<port>] [--metrics-host=127.0.0.1] [--reload]` | Process queued jobs in priority queue order |
| `queue:status` | `[--connection=<name>] [--json]` | Show how many jobs wait, are delayed, run and failed |
| `queue:failed` | `[--connection=<name>] [--limit=50] [--json]` | List the newest failed jobs |
| `queue:show` | `<uuid> [--connection=<name>]` | Show a failed job's arguments, attempts and traceback, without secrets |
| `queue:retry` | `<uuid\|all> [--connection=<name>]` | Re-queue one or all failed jobs |
| `queue:forget` | `<uuid> [--connection=<name>]` | Delete one failed job record |
| `queue:flush` | `[--connection=<name>]` | Delete all failed job records |
| `queue:clear` | `[--queue=<name>] [--connection=<name>]` | Delete waiting jobs from a queue |
| `workflow:list` | `[--status=<status>] [--limit=50]` | List durable workflow runs |
| `workflow:inspect` | `<run_id>` | Show workflow run state and step history |
| `workflow:cancel` | `<run_id>` | Cancel an active workflow run |
| `workflow:retry` | `<run_id>` | Retry a failed, cancelled, or stranded run |
| `workflow:recover` | — | Re-queue overdue workflow runs whose worker died or job was lost |
| `workflow:prune` | `[--hours=24]` | Delete finished workflow runs older than `--hours` |
| `schedule:list` | `[--json]` | List scheduled tasks, cron expressions, next run, and guards |
| `schedule:run` | — | Run due tasks once (exits `1` if any task fails) |
| `schedule:work` | `[--interval=<sec>] [--quiet] [--reload]` | Run the minute-by-minute scheduler loop |

## Code Generators (`make:*`)

All generators write relative to the app root (`--dir=<path>` overrides, `--force` overwrites) and automatically update registry tuples where applicable:

| Generator | Output & Registry |
| --- | --- |
| `make:model <Name> [field:type ...] [-m] [-f] [--table=<t>]` | `app/models/<snake>.py` (exported in `app/models/__init__.py`); `-m` adds migration, `-f` adds factory |
| `make:migration <name> [field:type ...]` | `app/database/migrations/m<ts>_<name>.py` (appended to `MIGRATIONS`); infers `create_<table>` / `add_<col>_to_<table>` |
| `make:handler <Name>` | `app/handlers/<snake>.py` (+ React page or Jinja template for web apps; JSON for `Api*` or `--api`, with `--actions=index,show,...`) |
| `make:policy <Model>` | `app/models/<model>_policy.py` with fail-closed `auth.Ability` stubs |
| `make:seeder <Name>` | `app/database/seeders/<snake>_seeder.py` with `<Name>Seeder` (appended to `SEEDERS`) |
| `make:test <Name>` | `tests/feature/test_<snake>.py`, requesting the GET route of the handler of that name; behind a sign-in it checks that a guest is refused, and signs in with a token or a factory's user |
| `make:event <Name>` | `app/events/<snake>.py` frozen dataclass |
| `make:listener <Name> --event=<Event>` | `app/listeners/<snake>.py` (appended to `LISTENERS`; creates missing event too) |
| `make:job <Name>` | `app/jobs/<snake>.py` (appended to `JOBS`) |
| `make:command <Name> [--command=<ns:name>]` | `app/commands/<snake>.py` (appended to `COMMANDS`) |
| `make:notification <Name>` | `app/notifications/<snake>.py` |
| `make:workflow <Name>` | `app/workflows/<snake>.py` (appended to `WORKFLOWS`) |
| `make:mail <Name>` | `app/mails/<snake>.py` |
| `make:agent <Name>` | `app/agents/<snake>.py` (needs `karu[ai]`; adds `AI_MODEL` to `.env.example` if the file doesn't name it) |
| `make:package <name>` | New sibling distribution `karu-<name>/` (never overwrites) |

### Field Syntax for `make:model` and `make:migration`

```bash
uv run python main.py make:model Post author:User title body:text 'published_at?' -m -f
```

- Supported scalar types: `string`, `text`, `int`, `bigint`, `float`, `bool`, `decimal`, `date`, `time`, `datetime`, `enum`. A `string` column holds 255 characters.
- `status:enum:draft,paid` writes a `StrEnum` class above the model, such as `OrderStatus`, and a text column for its values. `make:migration` writes only the column.
- Model relation syntax: `author:User` creates `author_id` (indexed FK to `users`) and `author` relationship. Deleting a user with posts is refused (`on_delete="restrict"`); with `author:User?` their `author_id` becomes empty. Change the rule in the migration if the rows should go too.
- `make:model --team` makes a model whose rows belong to a team of [karu-teams](https://github.com/antosubash/karu/blob/main/packages/karu-teams/README.md): it gets `TeamOwned`, and its migration (with `-m`) a `team_id`.
- A length, precision and `unique` can't be given on the command line: set them in the migration.
- Suffix `?` marks a nullable field (quote in shells that expand `?`).
- Omitted types infer from suffix (`*_id` -> a relation to that model, with its foreign key, if the app has it, such as `user_id`, and else `string`, so that a `national_id` keeps its leading zeros, except `parent_id`, `owner_id` and `*_by_id`, which are `bigint`; `*_at` -> `datetime`, `*_on` -> `date`, `is_*` -> `bool`, `*_count` -> `int`, otherwise `string`).

## Environment Variables Reference

All settings are read via `karu.config.read_env()` / `from_env(env)`. Durations accept numbers in seconds (`60`) or suffixed strings (`30s`, `5m`, `2h`, `24h`).

### App & Server

| Variable | Default | Notes |
| --- | --- | --- |
| `APP_NAME` | `"Karu"` | Application display name |
| `APP_ENV` | `"production"` | `"local"`, `"testing"`, `"staging"`, `"production"` |
| `APP_DEBUG` | `false` | Enables debug error pages and `X-Karu-Reason` headers |
| `APP_URL` | `"http://localhost"` | Base URL for `TrustHosts`, signed URLs, and email links |
| `APP_KEY` | `""` | 256-bit base64 key (`karu key:generate`) |
| `APP_PREVIOUS_KEYS` | `""` | Comma-separated older keys for decryption rotation |
| `APP_TIMEZONE` | `"UTC"` | IANA timezone for scheduler and `karu.dates.today()`/`local()` |
| `APP_LOCALE` | `"en"` | Default fallback locale for `karu.i18n` |
| `SERVER_HOST` / `SERVER_PORT` | `"127.0.0.1"` / `8000` | Bind address for `serve` |
| `SERVER_WORKERS` / `WEB_CONCURRENCY` | `1` | Worker count checked by startup validation |
| `SERVER_BODY_TIMEOUT` | `60s` | Request body read timeout |
| `SERVER_SHUTDOWN_TIMEOUT` | `30s` | Graceful drain timeout |
| `SERVER_MAX_BODY_BYTES` | `10485760` (10 MiB) | Default max non-upload request body |
| `SERVER_MAX_UPLOAD_BYTES` | `52428800` (50 MiB) | Default max multipart upload body |
| `TRUSTED_PROXIES` | `""` *(empty, fail-closed)* | Comma-separated proxy IPs/CIDRs (or `*` with warning) |

### Database, Cache, Redis & Session

| Variable | Default | Notes |
| --- | --- | --- |
| `DB_URL` | `"sqlite+aiosqlite:///storage/karu.db"` | Relative SQLite paths resolve against `base_path` |
| `DB_READ_URLS` | `""` | Comma-separated read replica URLs |
| `DB_STICKY` | `true` | Pin reads to primary after a write in the same `UnitScope` |
| `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` | `5` / `10` | SQLAlchemy pool limits |
| `REDIS_URL` | `""` | Default Redis URL (`karu[redis]`) |
| `REDIS_MAX_CONNECTIONS` / `REDIS_POOL_TIMEOUT` | `50` / `5` | Blocking pool cap and wait timeout (seconds) |
| `CACHE_DRIVER` | `"memory"` | `memory`, `database`, `file`, `failover`, `discard`, `redis` |
| `CACHE_PREFIX` / `CACHE_URL` / `CACHE_PATH` | `"karu_cache"` / `""` / `<root>/storage/cache` | Cache namespace, Redis override, and file store path |
| `SESSION_DRIVER` | `"cookie"` | `cookie`, `database`, `memory`, `file`, `redis` |
| `SESSION_COOKIE` / `SESSION_LIFETIME` | `"karu_session"` / `7200s` | Cookie name and TTL |
| `SESSION_SECURE_COOKIE` / `SESSION_HTTP_ONLY` / `SESSION_SAME_SITE` | `true` / `true` / `"lax"` | Cookie security attributes (`lax`, `strict`, `none`) |
| `SESSION_DOMAIN` / `SESSION_PATH` | `""` / `"/"` | Cookie scope |
| `SESSION_PREFIX` / `SESSION_FILES_PATH` | `"karu_sess:"` / `<root>/storage/sessions` | Redis prefix and file store directory |

### Queues, Broadcast, Storage, Mail, Features, Search, Workflows & AI

| Variable | Default | Notes |
| --- | --- | --- |
| `QUEUE_DRIVER` | `"sync"` | `sync`, `memory`, `database`, `redis`, `discard` |
| `QUEUE_DEFAULT` / `QUEUE_RETRY_AFTER` / `QUEUE_TIMEOUT` / `QUEUE_PREFIX` | `"default"` / `90s` / `60s` / `"karu_q:"` | Queue defaults and Redis prefix |
| `BROADCAST_DRIVER` | `"local"` | `local`, `redis`, `log`, `null` |
| `BROADCAST_REDIS_CONNECTION` / `BROADCAST_PREFIX` | `"default"` / `"karu_broadcast"` | Redis pub/sub connection and channel prefix |
| `BROADCAST_OUTBOX_SIZE` / `BROADCAST_ALLOWED_ORIGINS` | `1024` / `""` | Per-socket frame cap and extra allowed WS origins |
| `BROADCAST_HISTORY` / `BROADCAST_HISTORY_TTL` | `0` / `24h` | Per-channel replay buffer size (`0` = off) and TTL |
| `BROADCAST_PRESENCE_TTL` / `BROADCAST_PRESENCE_HEARTBEAT` | `30s` / `10s` | Multi-node presence expiry and heartbeat interval |
| `BROADCAST_QUEUE` / `BROADCAST_QUEUE_CONNECTION` | `""` | Queue settings for `broadcast_queued` events |
| `FILESYSTEM_DISK` | `"local"` | Default disk (`local`, `public`, `s3`) |
| `STORAGE_LOCAL_ROOT` / `STORAGE_PUBLIC_ROOT` | `"storage/app"` / `"storage/app/public"` | Local disk roots |
| `STORAGE_LOCAL_URL` / `STORAGE_PUBLIC_URL` | `"/storage"` / `"/storage"` | URL prefixes or full CDN base URLs |
| `STORAGE_PUBLIC_DRIVER` / `S3_PUBLIC_PREFIX` / `STORAGE_PUBLIC_CACHE_CONTROL` | `"local"` / `"public"` / `"public, max-age=3600"` | Public disk backend (`local` or `s3`) and cache header |
| `S3_BUCKET` / `S3_REGION` / `S3_ENDPOINT` | `""` / `"us-east-1"` / `""` | S3-compatible bucket config (`karu[storage]`) |
| `S3_ACCESS_KEY_ID` / `S3_SECRET_ACCESS_KEY` / `S3_SESSION_TOKEN` | `""` | Explicit credentials (or ambient/IAM role if omitted) |
| `S3_ALLOW_HTTP` / `S3_FORCE_PATH_STYLE` / `S3_CONNECT_TIMEOUT` / `S3_TIMEOUT` | `false` / unset / `10s` / `30s` | Local MinIO/RustFS flags and HTTP timeouts |
| `MAIL_MAILER` | `"log"` | `log`, `discard`, `memory`, `smtp` (`karu[mail]`) |
| `MAIL_HOST` / `MAIL_PORT` / `MAIL_USE_TLS` / `MAIL_START_TLS` | `"127.0.0.1"` / `587` / `false` / `true` | SMTP server and TLS mode |
| `MAIL_USERNAME` / `MAIL_PASSWORD` / `MAIL_FROM_ADDRESS` / `MAIL_FROM_NAME` | `""` / `""` / `"noreply@example.com"` / the brand's name, or `APP_NAME` | SMTP auth and default sender |
| `FEATURE_STORE` | `"memory"` | `memory` or `database` (requires `features_migration()`) |
| `SEARCH_DRIVER` / `SEARCH_QUEUE` | `"null"` / `""` | `null`, `memory`, `database`, `pgvector`; optional async sync queue |
| `WORKFLOW_STORE` / `WORKFLOW_QUEUE` | `"database"` / `""` | `database` (`workflows_migration()`) or `memory` |
| `AI_MODEL` / `AI_CONVERSATION_STORE` / `AI_TRACE_CONTENT` / `AI_TIMEOUT` | `""` / `"database"` / `false` / `100.0` | Default Pydantic AI model, store (`conversations_migration()`), tracing, and timeout |

### Views, Inertia, CORS, Hashing, Logging, Metrics, Tracing & OpenAPI

| Variable | Default | Notes |
| --- | --- | --- |
| `VIEWS_PATH` / `PUBLIC_PATH` | `"resources/views"` / `"public"` | Template and static asset directories |
| `INERTIA_ROOT_VIEW` / `INERTIA_ENCRYPT_HISTORY` | `"app"` / unset | Root Jinja template and browser history encryption policy |
| `INERTIA_SSR_ENABLED` / `INERTIA_SSR_URL` / `INERTIA_SSR_TIMEOUT` | `false` / `"http://127.0.0.1:13714/render"` / `2s` | React server-side rendering daemon |
| `INERTIA_DEVTOOLS_HOSTS` | `""` | Allowed hosts for Inertia DevTools |
| `CORS_ALLOWED_ORIGINS` / `CORS_ALLOWED_ORIGIN_PATTERNS` | `""` | Allowed origins (never `*` with `CORS_ALLOW_CREDENTIALS=true`) |
| `CORS_ALLOWED_METHODS` / `CORS_ALLOWED_HEADERS` / `CORS_EXPOSED_HEADERS` / `CORS_ALLOW_CREDENTIALS` / `CORS_MAX_AGE` | `*` / `*` / `""` / `false` / `0` | CORS policy |
| `HASH_DRIVER` / `HASH_MAX_CONCURRENCY` | `"argon2id"` / `4` | `argon2id` (`argon2`) or `bcrypt` (`karu[bcrypt]`) |
| `HASH_TIME_COST` / `HASH_MEMORY_COST` / `HASH_PARALLELISM` / `HASH_BCRYPT_ROUNDS` | `3` / `65536` / `1` / `12` | Password hashing work factors |
| `LOG_CHANNEL` / `LOG_LEVEL` / `LOG_PATH` / `LOG_DAYS` / `LOG_FORMAT` / `LOG_ACCESS_LEVEL` | `"stderr"` / `"INFO"` / `"storage/logs/karu.log"` / `14` / `""` / `""` | Structured logging settings |
| `METRICS_ENABLED` / `METRICS_PATH` / `METRICS_AUTH_TOKEN` | `false` / `"/metrics"` / `""` | Prometheus exposition |
| `TRACING_ENABLED` / `TRACING_SERVICE_NAME` / `TRACING_ENDPOINT` / `TRACING_SAMPLE_RATIO` / `TRACING_IGNORE_INCOMING_HEADERS` / `TRACING_HEADERS` | `false` / `"karu"` / `""` / `1.0` / `false` / `""` | OpenTelemetry tracing (`karu[otel]`) |
| `OPENAPI_ENABLED` / `OPENAPI_TITLE` / `OPENAPI_VERSION` / `OPENAPI_PATH` / `OPENAPI_DOCS_PATH` / `OPENAPI_SCALAR_PATH` | `false` / `""` / `"1.0.0"` / `"/openapi.json"` / `"/docs"` / `"/scalar"` | OpenAPI 3.1 spec and interactive UIs |

## Admin Panel (`karu-admin`)

`karu-admin` is a companion package (versioned alongside Karu) that adds a server-rendered admin panel at `/admin` with zero frontend build required — it works in React, SSR, and `--api` apps alike.

### Installing and Wiring

```bash
uv add karu-admin
```

```python
from karu import Options
from karu.auth import ModelUsers
from karu.validation import MaxLen, field
from karu_admin import AdminPackage, Resource, anyone

options = Options(
    users=ModelUsers(User, remember_token_col="remember_token_hash"),
    packages=(
        AdminPackage(
            can_operate=lambda user: user.is_owner,
            resources=(
                Resource(
                    Note,
                    rules=(field("title", MaxLen(200)),),
                    can_create=anyone,
                    can_edit=anyone,
                    can_delete=anyone,
                ),
                Resource(User, columns=(User.name, User.email)),
            ),
        ),
    ),
)
```

Create its tables (`admin_members`, `admin_task_runs`, `admin_changes`, `admin_setup`) and set up your first admin via the browser wizard (`admin:setup`) or CLI (`admin:grant`):

```bash
uv run python main.py migrate
uv run python main.py admin:setup
```

### Key Features and Commands

- **First-run setup wizard:** While no admin exists (with the default `is_member` rule), `/admin` leads to `/admin/setup`. Run `admin:setup` to print a 30-minute signed link that creates or claims the first admin account, signs you in, and permanently closes `/admin/setup` (`404` thereafter).
- **Model CRUD:** Search, sort, paginate, create, edit, soft-delete, and restore listed `Resource` models. Columns marked `info=orm.HIDDEN` and `orm.EncryptedText` are never queried, shown, or edited.
- **Operational pages (`can_operate`):** "Needs attention" overview, failed queue jobs (inspect/retry/delete), scheduled tasks (next run, late detection, run now), durable workflows (inspect/retry/cancel), cache stores (clear), feature flags (override/reset), and audit history.
- **Admin CLI commands:**
  - `admin:setup` — print a 30-minute one-time signed link to create or claim the first admin in the browser
  - `admin:grant <email>` — grant panel access (offers to create the user if missing, for `orm.Model` apps)
  - `admin:revoke <email>` — revoke access immediately
  - `admin:members` — list granted admins
  - `admin:check [--mail=<addr>]` — check for failed jobs, pending migrations, late tasks, or failed workflows (exits `1` if issues exist; schedule with `--mail=` for alerting)
  - `admin:prune-history --days=365` — prune old audit history entries

Your app, or another package, can add pages of its own with `AdminPackage(pages=(AdminPages(name=..., label=..., routes=...),))`. They are under `/admin/<name>`, behind the sign-in and the CSRF check of the panel, and only whom `can_view` lets in (by default whom `can_operate` does) may use them. With `tenant_names={Mixin: Model.name}`, they also say what names the tenants of a kind, and those users see the names instead of keys in records of `orm.TenantOwned` models, and choose one from a list.

The panel shows the records of all tenants of a model with `orm.TenantOwned`, so its `Resource` needs a `can_view` that only lets in the people who run the app.

See `packages/karu-admin/README.md` for full configuration options (`path`, `can_enter`, `session`, translations, and caveats).

## Page Builder (`karu-pages`)

`karu-pages` is a companion package (versioned alongside Karu) that adds a drag-and-drop visual page builder and CMS at `/builder` and serves published pages at `/pages/{slug}` with zero frontend build required.

### Installing and Wiring

```bash
uv add karu-pages
```

```python
from karu import Options
from karu.auth import ModelUsers
from karu_pages import PagesPackage

options = Options(
    users=ModelUsers(User, remember_token_col="remember_token_hash"),
    packages=(
        PagesPackage(
            can_edit=lambda user: user.is_staff,  # defaults to no_one; or an Ability
        ),
    ),
)
```

`can_edit` gets the signed-in user. `is_staff` stands for a column of your own that no form can set. Whoever may edit can publish pages on your domain, add redirects and read what visitors sent through forms. `anyone` means every account, also one that just signed up, so use it only when nobody but your team can get an account. With karu-admin, `can_edit=karu_admin.is_member` lets in whoever `admin:grant` let in, so you need no column.

Create its tables (`pages`, `pages_snapshots`, `pages_redirects`, `pages_synced_blocks`, `pages_menus`, `pages_chrome`, `pages_media`, `pages_form_submissions`):

```bash
uv run python main.py migrate
```

### Key Features and Commands

- **Visual builder & zero-JS public pages:** 22 built-in components (including responsive `navbar`, `footer`, and `site-menu`), reusable 2-level navigation menus, named site headers & footers with per-page overrides and multi-layer caching, strict CSP, automatic point-in-time snapshots, draft/publish lifecycle, redirects, synced sections, forms, media library, and sitemaps.
- **Cross-package extensibility:** Other packages contribute custom components, vendor stylesheets, SVG icons, and presets via `karu_pages.extend(r)` (backed by `karu.builder(r, PageBuilder)`).
- **Page Builder CLI commands:** `pages:list`, `pages:create`, `pages:publish`, `pages:unpublish`, `pages:export`, `pages:import [--dry-run] [--as-draft]`, `pages:snapshots`, `pages:snapshot`, `pages:rollback <id>`, `pages:schedule-run`.

See `packages/karu-pages/README.md` for full options, custom components, client-rendered widgets, and lifecycle events.

## Content and Newsletter (`karu-content`)

`karu-content` is a companion package (versioned alongside Karu) for articles, news and other collections of your own, with feeds and a self-hosted newsletter. Entries are written in Markdown or in the page builder, and can have translations. The studio is at `/content-studio`, and it needs no frontend build.

```bash
uv add karu-content
```

```python
from karu import Options
from karu.auth import ModelUsers
from karu_content import Collection, ContentPackage

options = Options(
    users=ModelUsers(User, remember_token_col="remember_token_hash"),
    packages=(
        ContentPackage(
            can_edit=lambda user: user.is_staff,  # defaults to no_one; or an Ability
            collections=(Collection(slug="articles", label="Articles", path="/articles"),),
        ),
    ),
)
```

```bash
uv run python main.py migrate
```

`can_edit` works as for the page builder above. The package registers `PagesPackage` itself, with the same `can_edit`, unless your app already did. So to give the page builder its own options or its own `can_edit`, list your `PagesPackage` **before** `ContentPackage`: listed after it, the app doesn't start. The newsletter needs `MAIL_TRANSPORT` and, for more than a few readers, a queue (`QUEUE_DRIVER=database` or `redis` with `queue:work`). Scheduled entries need `schedule:work` with `karu[schedule]`.

Names of collections and fields are translated where they are shown: mark them with `gettext_noop()`, then run `i18n:extract`.

Commands: `content:sync [path] [--prune]`, `content:entries`, `content:publish <collection> <slug>`, `content:schedule-run`, `content:snapshots`, `content:snapshot`, `content:rollback <id>`, `content:subscribers`, `content:send-issue <issue_id>`.

See [its README](https://github.com/antosubash/karu/blob/main/packages/karu-content/README.md) (`docs:search` and `read_doc("karu-content.md")` once it is installed) for custom fields, Markdown files, languages, caching and the newsletter.

## Teams and Roles (`karu-teams`)

`karu-teams` is a companion package (versioned alongside Karu) that adds roles for the whole app, teams whose records other teams don't see, invitations by mail, and pages for members at `/teams`. `karu new --auth --teams` makes an app that has it. [Teams](validation-and-security.md#teams-karu-teams) says how to use it, and [its README](https://github.com/antosubash/karu/blob/main/packages/karu-teams/README.md) has every option.

Commands: `teams:grant <email> <role>`, `teams:revoke <email> <role>`, `teams:roles`, and `teams:prune-invitations [--days=<n>]`, which belongs on the schedule.
