# CLI, Generators, Environment & Admin Reference

Quick lookup for every Karu CLI command, code generator, environment variable, and the companion modules `karu-contrib[admin]`, `karu-contrib[pages]`, `karu-contrib[content]` and `karu-contrib[teams]`.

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
| `docs:read` | `<doc> [--section=<query>]` | Read a bundled or add-on Markdown guide (optionally filtered to matching heading section(s)) |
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
| `verify` | `[--manifest] [--browser] [--report=<path>] [--no-report] [--json] [--no-structure] [--strict]` | Verify migrations, structure, route refs, auth/CSRF guards, links, boundaries, and optional browser snapshots |
| `event:list` | — | List registered event listeners |
| `vendor:publish` | `[--namespace=<ns>] [--force]` | Publish package views and static assets into the app |
| `cache:clear` | `[store]` | Flush a cache store (default store if omitted) |
| `cache:prune` | `[store]` | Remove expired entries from a cache store |
| `feature:purge` | `[names...]` | Purge stored feature flag values and overrides |
| `feature:override` | `<name> <on\|off>` | Give every check of a flag one answer (needs `FEATURE_STORE=database`) |
| `feature:reset` | `<name>` | Remove the override of a flag |
| `i18n:extract` | `[locales...] [--with-framework] [--with-packages]` | Extract translatable strings into `locales/<locale>/LC_MESSAGES/*.po` (`--with-framework` also writes `LC_MESSAGES/karu.po`; `--with-packages` includes untranslated package strings) |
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
| `make:handler <Name> [--auth]` | `app/handlers/<snake>.py` (+ React page or Jinja template for web apps, wrapped in `AppShell`/`layouts/app.html` with `--auth`; JSON for `Api*` or `--api`, with `--actions=index,show,...`) |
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
| `make:agent <Name>` | `app/agents/<snake>.py` (needs `karu[ai]`; configure via `Options(ai_model=...)` or `"ai.model"` runtime setting) |
| `make:package <name>` | New sibling distribution `karu-<name>/` (never overwrites) |

### Field Syntax for `make:model` and `make:migration`

```bash
uv run python main.py make:model Post author:User title body:text 'published_at?' -m -f
```

- Supported scalar types: `string`, `text`, `int`, `bigint`, `float`, `bool`, `decimal`, `date`, `time`, `datetime`, `enum`, `json`, `encrypted`. A `string` column holds 255 characters.
- `status:enum:draft,paid` writes a `StrEnum` class above the model, such as `OrderStatus`, and a text column for its values. `make:migration` writes only the column.
- Model relation syntax: `author:User` creates `author_id` (indexed FK to `users`) and `author` relationship. Deleting a user with posts is refused (`on_delete="restrict"`); with `author:User?` their `author_id` becomes empty. Change the rule in the migration if the rows should go too.
- `make:model --team` makes a model whose rows belong to a team of [karu-contrib[teams]](https://github.com/antosubash/karu-contrib/blob/main/docs/teams.md): it gets `TeamOwned`, and its migration (with `-m`) a `team_id`.
- A length, precision and `unique` can't be given on the command line: set them in the migration.
- Suffix `?` marks a nullable field (quote in shells that expand `?`).
- Omitted types infer from suffix (`*_id` -> a relation to that model, with its foreign key, if the app has it, such as `user_id`, and else `string`, so that a `national_id` keeps its leading zeros, except `parent_id`, `owner_id` and `*_by_id`, which are `bigint`; `*_at` -> `datetime`, `*_on` -> `date`, `is_*` -> `bool`, `*_count` -> `int`, otherwise `string`).

## Environment Variables Reference

Karu keeps `.env` focused on deployment and boot-time essentials (secrets, URLs, host/port, driver/store selection, and deployment toggles). Static application options live on `Config` / `Options` in `app/bootstrap.py`, and operator-editable values live in [`karu.settings`](structure-and-config.md#runtime-settings-karusettings). All env vars are read via `karu.config.read_env()` / `from_env(env)`.

### App & Server

| Variable | Default | Notes |
| --- | --- | --- |
| `APP_ENV` | `"production"` | `"local"`, `"testing"`, `"staging"`, `"production"` |
| `APP_CLUSTER` | `false` | Enables strict multi-node boot validation (rejects local `memory`/`file`/SQLite drivers) |
| `APP_DEBUG` | `false` | Enables debug error pages and `X-Karu-Reason` headers |
| `APP_URL` | `"http://localhost"` | Base URL for `TrustHosts`, signed URLs, and email links |
| `ASSET_URL` | `""` | Optional CDN / base URL prefix for Vite assets |
| `APP_KEY` | `""` | 256-bit base64 key (`karu key:generate`) |
| `APP_PREVIOUS_KEYS` | `""` | Comma-separated older keys for decryption rotation |
| `SERVER_HOST` / `SERVER_PORT` | `"127.0.0.1"` / `8000` | Bind address for `serve` |
| `SERVER_WORKERS` / `WEB_CONCURRENCY` | `1` | Worker count checked by startup validation |
| `TRUSTED_PROXIES` | `""` *(empty, fail-closed)* | Comma-separated proxy IPs/CIDRs (or `*` with warning) |
| `TRUSTED_HEADERS` | `""` *(all forwarded headers)* | Comma-separated allowlist of forwarded headers honored from `TRUSTED_PROXIES` |

### Database, Cache, Redis & Session

| Variable | Default | Notes |
| --- | --- | --- |
| `DB_URL` | `"sqlite+aiosqlite:///storage/karu.db"` | Relative SQLite paths resolve against `base_path` |
| `DB_READ_URLS` | `""` | Comma-separated read replica URLs |
| `DB_POOL_SIZE` | `10` | Base connection pool size for PostgreSQL (minimum `1`) |
| `DB_MAX_OVERFLOW` | `20` | Extra connections allowed above `DB_POOL_SIZE` (minimum `0`) |
| `REDIS_URL` | `""` | Default Redis URL (`karu[redis]`) |
| `CACHE_DRIVER` / `CACHE_URL` | `"memory"` / `""` | `memory`, `database`, `file`, `failover`, `discard`, `redis`; optional Redis URL override |
| `SESSION_DRIVER` / `SESSION_SECURE_COOKIE` | `"cookie"` / `true` | `cookie`, `database`, `memory`, `file`, `redis`; set `false` for local HTTP |

### Drivers, Stores, Storage, Mail & Subsystems

| Variable | Default | Notes |
| --- | --- | --- |
| `QUEUE_DRIVER` | `"sync"` | `sync`, `memory`, `database`, `redis`, `discard` |
| `QUEUE_CACHE_STORE` | `""` *(default cache store)* | Named cache store for unique, debounced, and rate-limited job locks |
| `BROADCAST_DRIVER` | `"local"` | `local`, `redis`, `log`, `null` |
| `FILESYSTEM_DISK` | `"local"` | Default disk (`local`, `public`, `s3`) |
| `STORAGE_PUBLIC_DRIVER` / `STORAGE_PUBLIC_URL` | `"local"` / `"/storage"` | Public disk backend (`local` or `s3`) and public/CDN base URL |
| `S3_BUCKET` / `S3_REGION` / `S3_ENDPOINT` | `""` / `"us-east-1"` / `""` | S3-compatible bucket config (`karu[storage]`) |
| `S3_ACCESS_KEY_ID` / `S3_SECRET_ACCESS_KEY` / `S3_SESSION_TOKEN` | `""` | Explicit credentials (or ambient/IAM role if omitted) |
| `S3_ALLOW_HTTP` / `S3_FORCE_PATH_STYLE` | `false` / unset | Local MinIO/RustFS flags |
| `MAIL_MAILER` | `"log"` | `log`, `discard`, `memory`, `smtp` (`karu[mail]`) |
| `MAIL_HOST` / `MAIL_PORT` / `MAIL_USE_TLS` / `MAIL_START_TLS` | `"127.0.0.1"` / `587` / `false` / `true` | SMTP server and TLS mode |
| `MAIL_USERNAME` / `MAIL_PASSWORD` | `""` / `""` | SMTP credentials (sender name/address are runtime settings) |
| `SETTINGS_STORE` | `"memory"` | `memory` or `database` (requires `settings_migration()`) |
| `FEATURE_STORE` | `"memory"` | `memory` or `database` (requires `features_migration()`) |
| `SEARCH_DRIVER` | `"null"` | `null`, `memory`, `database`, `pgvector` |
| `WORKFLOW_STORE` | `"database"` | `database` (`workflows_migration()`) or `memory` |
| `AI_CONVERSATION_STORE` | `"database"` | `database` (`conversations_migration()`) or `memory` (`ai.model`, `ai.embedding_model`, `ai.timeout`, `ai.trace_content` are runtime settings) |

### Inertia SSR, CORS, Logging, Metrics, Tracing & OpenAPI

| Variable | Default | Notes |
| --- | --- | --- |
| `INERTIA_SSR_ENABLED` / `INERTIA_SSR_URL` | `false` / `"http://127.0.0.1:13714/render"` | React server-side rendering daemon |
| `CORS_ALLOWED_ORIGINS` | `""` | Allowed browser origins (other CORS options live on `CORSConfig`) |
| `LOG_CHANNEL` / `LOG_LEVEL` | `"stderr"` / `"INFO"` | Structured logging sink and minimum level |
| `METRICS_ENABLED` / `METRICS_AUTH_TOKEN` | `false` / `""` | Prometheus exposition toggle and bearer token |
| `TRACING_ENABLED` / `TRACING_ENDPOINT` / `TRACING_HEADERS` | `false` / `""` / `""` | OpenTelemetry tracing (`karu[otel]`) |
| `OPENAPI_ENABLED` | `false` | Opt-in OpenAPI 3.1 spec and interactive UIs |

## Admin Panel (`karu-contrib[admin]`)

`karu-contrib[admin]` (`karu_contrib.admin`) adds a server-rendered admin panel at `/admin` with zero frontend build required — it works in React, SSR, and `--api` apps alike.

### Installing and Wiring

```bash
uv add "karu-contrib[admin]"
```

```python
from karu import Options
from karu.auth import ModelUsers
from karu.validation import MaxLen, field
from karu_contrib.admin import AdminPackage, Resource, anyone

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
- **Model CRUD:** Search, sort, paginate, create, edit, soft-delete, and restore listed `Resource` models. By default a `Resource`'s URL slug is `__tablename__.replace("_", "-")` (for example, `workspace_projects` is served at `/admin/data/workspace-projects`). Columns marked `info=orm.HIDDEN` and `orm.EncryptedText` are never queried, shown, or edited.
- **Operational pages (`can_operate`):** "Needs attention" overview, failed queue jobs (inspect/retry/delete), scheduled tasks (next run, late detection, run now), durable workflows (inspect/retry/cancel), cache stores (clear), feature flags (override/reset), runtime settings (edit/reset), and audit history.
- **Admin CLI commands:**
  - `admin:setup` — print a 30-minute one-time signed link to create or claim the first admin in the browser
  - `admin:grant <email>` — grant panel access (offers to create the user if missing, for `orm.Model` apps)
  - `admin:revoke <email>` — revoke access immediately
  - `admin:members` — list granted admins
  - `admin:check [--mail=<addr>]` — check for failed jobs, pending migrations, late tasks, or failed workflows (exits `1` if issues exist; schedule with `--mail=` for alerting)
  - `admin:prune-history --days=365` — prune old audit history entries

Your app, or another package, can add pages of its own with `AdminPackage(pages=(AdminPages(name=..., label=..., routes=...),))`. They are under `/admin/<name>`, behind the sign-in and the CSRF check of the panel, and only whom `can_view` lets in (by default whom `can_operate` does) may use them. With `tenant_names={Mixin: Model.name}`, they also say what names the tenants of a kind, and those users see the names instead of keys in records of `orm.TenantOwned` models, and choose one from a list.

The panel shows the records of all tenants of a model with `orm.TenantOwned`, so its `Resource` needs a `can_view` that only lets in the people who run the app.

See [the admin guide](https://github.com/antosubash/karu-contrib/blob/main/docs/admin.md) for full configuration options (`path`, `can_enter`, `session`, translations, and caveats).

## Page Builder (`karu-contrib[pages]`)

`karu-contrib[pages]` (`karu_contrib.pages`) adds a drag-and-drop visual page builder and CMS at `/builder` and serves published pages at `/pages/{slug}` with zero frontend build required.

### Installing and Wiring

```bash
uv add "karu-contrib[pages]"
```

```python
from karu import Options
from karu.auth import ModelUsers
from karu_contrib.pages import PagesPackage

options = Options(
    users=ModelUsers(User, remember_token_col="remember_token_hash"),
    packages=(
        PagesPackage(
            can_edit=lambda user: user.is_staff,  # defaults to no_one; or an Ability
        ),
    ),
)
```

`can_edit` gets the signed-in user. `is_staff` stands for a column of your own that no form can set. Whoever may edit can publish pages on your domain, add redirects and read what visitors sent through forms. `anyone` means every account, also one that just signed up, so use it only when nobody but your team can get an account. With `karu-contrib[admin]`, `can_edit=karu_contrib.admin.is_member` lets in whoever `admin:grant` let in, so you need no column.

Create its tables (`pages`, `pages_snapshots`, `pages_redirects`, `pages_synced_blocks`, `pages_menus`, `pages_chrome`, `pages_media`, `pages_form_submissions`):

```bash
uv run python main.py migrate
```

### Key Features and Commands

- **Visual builder & zero-JS public pages:** 22 built-in components (including responsive `navbar`, `footer`, and `site-menu`), reusable 2-level navigation menus, named site headers & footers with per-page overrides and multi-layer caching, strict CSP, automatic point-in-time snapshots, draft/publish lifecycle, redirects, synced sections, forms, media library, and sitemaps.
- **Cross-package extensibility:** Other packages contribute custom components, vendor stylesheets, SVG icons, and presets via `karu_contrib.pages.extend(r)` (backed by `karu.builder(r, PageBuilder)`).
- **Page Builder CLI commands:** `pages:list`, `pages:create`, `pages:publish`, `pages:unpublish`, `pages:export`, `pages:import [--dry-run] [--as-draft]`, `pages:snapshots`, `pages:snapshot`, `pages:rollback <id>`, `pages:schedule-run`.

See [the pages guide](https://github.com/antosubash/karu-contrib/blob/main/docs/pages.md) for full options, custom components, client-rendered widgets, and lifecycle events.

## Content and Newsletter (`karu-contrib[content]`)

`karu-contrib[content]` (`karu_contrib.content`) adds articles, news and other collections of your own, with feeds and a self-hosted newsletter. Entries are written in Markdown or in the page builder, and can have translations. The studio is at `/content-studio`, and it needs no frontend build.

```bash
uv add "karu-contrib[content]"
```

```python
from karu import Options
from karu.auth import ModelUsers
from karu_contrib.content import Collection, ContentPackage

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

`can_edit` works as for the page builder above. The package registers `PagesPackage` itself, with the same `can_edit`, unless your app already did. So to give the page builder its own options or its own `can_edit`, list your `PagesPackage` **before** `ContentPackage`: listed after it, the app doesn't start. The newsletter needs `MAIL_MAILER` and, for more than a few readers, a queue (`QUEUE_DRIVER=database` or `redis` with `queue:work`). Scheduled entries need `schedule:work` with `karu[schedule]`.

Names of collections and fields are translated where they are shown: mark them with `gettext_noop()`, then run `i18n:extract`.

Commands: `content:sync [path] [--prune]`, `content:entries`, `content:publish <collection> <slug>`, `content:schedule-run`, `content:snapshots`, `content:snapshot`, `content:rollback <id>`, `content:subscribers`, `content:send-issue <issue_id>`.

See [the content guide](https://github.com/antosubash/karu-contrib/blob/main/docs/content.md) for custom fields, Markdown files, languages, caching and the newsletter.

## Teams and Roles (`karu-contrib[teams]`)

`karu-contrib[teams]` (`karu_contrib.teams`) adds roles for the whole app, teams whose records other teams don't see, invitations by mail, and pages for members at `/teams`. `karu new --auth --teams` makes an app that has it. [Teams](validation-and-security.md#teams-karu-contribteams) says how to use it, and [the teams guide](https://github.com/antosubash/karu-contrib/blob/main/docs/teams.md) has every option.

Commands: `teams:grant <email> <role>`, `teams:revoke <email> <role>`, `teams:roles`, and `teams:prune-invitations [--days=<n>]`, which belongs on the schedule.

## ML Model Serving (`karu-contrib[ml]`)

`karu-contrib[ml]` (`karu_contrib.ml`) provides an async model-serving spine with zero ML runtime dependencies: `MLPackage` and `ModelRegistry` (`background`, `eager`, or `lazy` loading, process-role `groups`, readiness reporting, and graceful `ModelLease` draining), `InferencePool` (bounded thread pool with admission backpressure), `MicroBatcher` (dynamic request coalescing), `stage_artifact` (streaming SHA-256 verification), and `MLFake` (`fake_ml`) for tests. See [the ML guide](https://github.com/antosubash/karu-contrib/blob/main/docs/ml.md).

## Resource Sharing (`karu-contrib[sharing]`)

`karu-contrib[sharing]` (`karu_contrib.sharing`) adds generic row-level resource sharing (`SharingPackage`) for database records with users, teams, or custom subjects, supporting role hierarchies, expiration, single-query SQLAlchemy filtering, policy helpers, and an in-memory test fake. Install with `uv add "karu-contrib[sharing]"` and run `migrate`. See [the sharing guide](https://github.com/antosubash/karu-contrib/blob/main/docs/sharing.md).

## Analytics (`karu-contrib[analytics]`)

`karu-contrib[analytics]` (`karu_contrib.analytics`) adds self-hosted, privacy-first page-visit and operational analytics (`AnalyticsPackage`) backed by SQLite or PostgreSQL with no external services or tracking cookies, plus a dashboard at `/analytics` (pass `can_view=...` outside `APP_ENV=local`). Install with `uv add "karu-contrib[analytics]"` and run `migrate`. See [the analytics guide](https://github.com/antosubash/karu-contrib/blob/main/docs/analytics.md).
