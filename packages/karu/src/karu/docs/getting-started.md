# Getting Started

This guide walks through installing Karu, understanding how a Karu application is wired, and building your first feature from database migration to test.

## Prerequisites

- **Python 3.12+** and [uv](https://docs.astral.sh/uv/)
- **[pnpm](https://pnpm.io/)** and **Node.js 22+** (only for the default React + Inertia frontend; skip with `--api` or `--jinja`)

## Creating a New App

Scaffold a full-stack app with Inertia v3, React, TypeScript, Vite, and Tailwind CSS:

```bash
uvx karu new my-app
cd my-app
uv sync
pnpm install && pnpm run build
uv run python main.py migrate
uv run python main.py serve --reload
```

Open `http://127.0.0.1:8000` in your browser, and run the test suite with `uv run pytest`.

### Choosing a Template and Backing Services

`karu new` accepts flags to tailor the generated project:

| Flag | What it creates |
| --- | --- |
| *(default)* | Full-stack Inertia v3 + React + Vite + Tailwind app with `User` model, sessions, CSRF, and localization |
| `--jinja` | Server-rendered Jinja2 HTML app (formerly `--ssr`, which still works) with sessions, CSRF, `karu.head`, and `public_asset_handler` (no Node required) |
| `--api` | Headless JSON API with OpenAPI 3.1 enabled (`OPENAPI_ENABLED=true`) and `/ready` probe (no Node required) |
| `--auth` | Adds sign-up, login, email verification, and password reset pages to the default or `--jinja` app (see [Build Login](authentication.md)) |
| `--admin` | Adds the [`karu-admin`](https://github.com/antosubash/karu/blob/main/packages/karu-admin/README.md) panel at `/admin`, in any kind of app. Let someone in with `uv run python main.py admin:grant <email>` |
| `--teams` | With `--auth`: teams, invitations and roles from [`karu-teams`](validation-and-security.md#teams-karu-teams), with pages at `/teams`. Not for `--api`, because an invitation opens a page. The roles are in `app/roles.py` |
| `--db=postgres` | Installs `karu[postgres]` and seeds PostgreSQL `DB_URL` in `.env` (default is `--db=sqlite`) |
| `--redis` | Installs `karu[redis]` and sets up Redis in `.env` for the queue, the cache and broadcasts. Jobs wait for a worker: `uv run python main.py queue:work` |
| `--dir=<path>` | Creates the app folder under `<path>` |
| `--no-git` | Skips `git init` |
| `--karu-source=<src>` | Installs Karu from `pypi`, a local checkout path, or `git+<url>[@<rev>]` (default `auto`) |
| `--force` | Overwrites a non-empty target directory |

For example, a PostgreSQL + Redis JSON API:

```bash
uvx karu new billing-api --api --db=postgres --redis
```

### Adding Optional Extras Later

Core Karu installs only what every app needs. Add extras as your app grows:

```bash
uv add "karu[postgres]"     # PostgreSQL async driver + SQLAlchemy + Alembic
uv add "karu[redis]"        # Redis cache, sessions, queues, and broadcast pub/sub
uv add "karu[storage]"      # S3 / R2 / MinIO object storage via obstore
uv add "karu[mail]"         # SMTP email transport via aiosmtplib
uv add "karu[push]"         # Push notifications in browsers and installed apps
uv add "karu[social]"       # OAuth2 / OIDC social login (GitHub, Google, Microsoft)
uv add "karu[i18n]"         # Gettext .po translations and Babel locale formatting
uv add "karu[ai]"           # Pydantic AI agent integration + streaming chat
uv add "karu[webhooks]"     # Standard Webhooks signing & verification
uv add "karu[otel]"         # Per-App OpenTelemetry tracing & OTLP export
uv add "karu[bcrypt]"       # bcrypt password hashing (Argon2id is built in)
uv add "karu[testing]"      # Faker helpers for factories (usually in dev dependencies)
```

For optional companion packages, add [`karu-admin`](cli-and-reference.md#admin-panel-karu-admin) (server-rendered admin panel), [`karu-pages`](cli-and-reference.md#page-builder-karu-pages) (drag-and-drop visual page builder), [`karu-content`](cli-and-reference.md#content-and-newsletter-karu-content) (articles, news and other collections, feeds and a newsletter) or [`karu-teams`](validation-and-security.md#teams-karu-teams) (teams, invitations and roles):

```bash
uv add karu-admin
uv add karu-content   # brings karu-pages with it
uv add karu-pages
uv add karu-teams
```

They have the same version as Karu and require exactly that version. Upgrade them together with Karu, such as with `uv lock --upgrade-package karu --upgrade-package karu-admin`.

Each package's full guide is its README, and it comes with the package. Once one is installed, `docs:search` searches it too, and `read_doc("karu-content.md")` (or `karu-admin.md`, `karu-pages.md`, `karu-teams.md`) prints it.

### Upgrading

```bash
uv lock --upgrade-package karu   # add --upgrade-package for karu-admin, karu-content, karu-pages and karu-teams
uv sync
uv run karu agents:update        # AGENTS.md and the agent skills
uv run pytest
```

Read the [release notes](https://github.com/antosubash/karu/releases) for every version you skip; a change that needs something from your app says so there.

`uv` upgrades the packages, and `agents:update` brings the guides your coding agent reads up to the same version. It replaces the skills that Karu ships, so put your own rules in `AGENTS.md` or in a skill folder of your own. An `AGENTS.md` that you never changed is replaced too; Karu knows from `.agents/.karu-agents.sha256`, which you commit with the guides. One you changed is kept, as is one from an app made before that file existed, and the new text is written to `AGENTS.md.new` for you to merge; `--force` replaces it instead.

## How Karu Works

Four ideas shape every Karu application:

### 1. Explicit Wiring in `app/bootstrap.py`

Karu never scans folders to discover routes, models, jobs, or commands. Everything the app runs is declared on an immutable `Options` object in `app/bootstrap.py`:

```python
from pathlib import Path

from karu import App, Options, Registrar, Routes
from karu.config import Config, Env

APP_ROOT = Path(__file__).resolve().parent.parent


def create_options(env: Env | None = None) -> Options:
    return Options(
        env=env,
        base_path=APP_ROOT,
        routes=Routes(web=web_routes, api=api_routes, health="/up", ready="/ready"),
        migrations=MIGRATIONS,
        seeders=SEEDERS,
        commands=COMMANDS,
        listeners=LISTENERS,
        jobs=JOBS,
        schedule=register_schedule,
    )


def create_app() -> App:
    return App(create_options())
```

Both `main.py` (CLI and `serve`) and `tests/conftest.py` (`TestClient`) build the application from `create_options()`, so tests exercise your real wiring.

### 2. Fail-Fast Startup

`App(options)` validates configuration, packages, middleware, route conflicts, and required extras at boot. If anything is wrong, Karu collects every problem into a single `karu.StartupError` (`ExceptionGroup`) before accepting a request.

### 3. Zero Global State and `UnitScope`

Karu holds no global singletons. Every HTTP request, WebSocket connection, queued job, scheduled task, console command, and `async with app.scope():` block runs inside its own `ContextVar`-backed `UnitScope`.

Because nothing is global:

- Multiple `App` instances can run in the same process with different configs and databases.
- Tests run in parallel with isolated clocks, sessions, databases, and fakes.
- Context-bound helpers (`karu.require_app()`, `karu.db.session()`, `karu.auth.user()`, `karu.dates.now()`, `karu.log.info()`, `karu.event.dispatch()`) automatically resolve to the active unit of work.

Outside a request, job, or command (for example in a one-off script), enter a scope explicitly:

```python
async with app, app.scope():
    ...
```

### 4. Standard Application Layout

Every scaffolded app follows the same directory layout, checked by `tests/test_standards.py`:

```text
my-app/
├── main.py                      # Entrypoint calling karu.run(create_options())
├── app/
│   ├── bootstrap.py             # create_options() and create_app()
│   ├── services.py              # Shared clients built once at startup (Services.build)
│   ├── middleware.py            # Shared Inertia props (React apps)
│   ├── routes/
│   │   ├── web.py               # Browser routes (sessions, CSRF, Inertia/Jinja)
│   │   ├── api.py               # JSON API routes (mounted under /api)
│   │   └── channels.py          # Broadcast channel authorizers
│   ├── handlers/                # One module per resource (index, create, store, show, edit, update, destroy)
│   ├── models/                  # SQLAlchemy 2.1 models (karu.orm) and *_policy.py files
│   ├── actions/                 # Reusable multi-step async functions
│   ├── commands/                # Console commands (COMMANDS tuple) and schedule.py
│   ├── jobs/                    # Queued jobs (JOBS tuple)
│   ├── events/                  # Frozen event dataclasses
│   ├── listeners/               # Event listeners (LISTENERS tuple)
│   └── database/
│       ├── migrations/          # Forward-only migrations (MIGRATIONS tuple)
│       ├── seeders/             # Seeders (SEEDERS tuple)
│       └── factories/           # Model factories
├── resources/                   # Views, React pages, CSS (for web apps)
├── locales/                     # Gettext .po translation catalogs (when using i18n)
├── tests/
│   ├── conftest.py              # Shared client fixture
│   ├── test_standards.py        # Structural checks (contract_app_structure)
│   └── feature/                 # One test file per handler
├── AGENTS.md                    # Project guide and skill/doc finder for coding agents
└── .agents/skills/              # Task-oriented Karu skills shipped with the app
```

Add `app/mails/`, `app/notifications/`, `app/workflows/`, `app/agents/`, `app/features/`, and `app/rules/` as your application needs them. An app with [teams](validation-and-security.md#teams-karu-teams) has `app/roles.py` for its roles.

## Building Your First Feature

Suppose you want a `Task` resource with a title, completion flag, JSON API endpoint, and feature test.

### Step 1: Generate the Files

Use the built-in `make:*` generators so file names, imports, and registry tuples (`MIGRATIONS`, `app/models/__init__.py`) are wired automatically:

```bash
uv run python main.py make:model Task title 'is_done:bool' -m -f
uv run python main.py make:handler ApiTasks
uv run python main.py make:test ApiTasks
```

Apply the migration:

```bash
uv run python main.py migrate
```

### Step 2: Implement the Handler

Keep handlers thin: validate input, authorize, act inside `db.session()`, and return a `karu.web.Response` using a response schema (not the raw ORM model):

```python
from __future__ import annotations

from typing import Annotated

from karu import db, orm
from karu.validation import validate_request
from karu.web import Request, Response, created, json_response
from pydantic import BaseModel, ConfigDict, StringConstraints
from sqlalchemy import select


class TaskForm(BaseModel):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    is_done: bool = False


class TaskItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    is_done: bool


async def index(request: Request) -> Response:
    del request
    async with db.session(read_only=True) as session:
        tasks = (await session.scalars(select(Task).order_by(Task.id.desc()))).all()
    return json_response({"items": [TaskItem.model_validate(t) for t in tasks]})


async def store(request: Request) -> Response:
    form = await validate_request(request, TaskForm)
    async with db.session() as session:
        task = Task(title=form.title, is_done=form.is_done)
        session.add(task)
        await session.flush()
    return created(TaskItem.model_validate(task))


async def show(request: Request) -> Response:
    async with db.session(read_only=True) as session:
        task = await orm.from_route(session, Task, request)
    return json_response(TaskItem.model_validate(task))
```

### Step 3: Register the Routes

In `app/routes/api.py`:

```python
from karu.routing import Router


def register(router: Router) -> None:
    router.name("api.").group(
        lambda r: r.resource("tasks", api_tasks, only=["index", "store", "show"])
    )
```

Verify the route table with:

```bash
uv run python main.py route:list
```

### Step 4: Write the Feature Test

In `tests/feature/test_api_tasks.py`:

```python
from karu.testing import TestClient


async def test_create_and_list_tasks(client: TestClient) -> None:
    async with client.refresh_database():
        created_res = await client.post_json("/api/tasks", {"title": "Ship docs"})
        created_res.assert_created().assert_json_path("title", "Ship docs")

        listed = await client.get("/api/tasks")
        listed.assert_ok().assert_json_count(1, "items")
```

Run checks:

```bash
uv run ruff check . && uv run ty check && uv run pytest
```

## Discovering Documentation Inside Your App

Every Karu installation bundles these guides inside the package so they always match your installed version:

```bash
# Search across all bundled guides by keyword or phrase
uv run python main.py docs:search "signed urls" --limit=10

# Print the directory containing all bundled .md guides (an add-on's guide, such as
# karu-content.md, isn't there: print it with karu.docs.read_doc("karu-content.md"))
uv run python -c "from karu.docs import docs_dir; print(docs_dir())"

# List all guides or read one directly from Python
uv run python -c "from karu.docs import list_docs; print('\n'.join(list_docs()))"
```

Scaffolded apps also ship with `AGENTS.md` and `.agents/skills/` containing focused checklists and runnable patterns for every area of the framework.

## Next Steps

- [Structure and Configuration](structure-and-config.md) — `Options`, `Services`, modular `Package`s, `Env`, encryption, and utilities.
- [HTTP and Routing](http-and-routing.md) — handlers, responses, middleware, OpenAPI 3.1, signed URLs, and error rendering.
- [Database and Migrations](database-and-migrations.md) and [Models and Factories](models-and-factories.md) — queries, sessions, concurrency safety, and migrations.
- [Build Login](authentication.md) — `karu new --auth`: sign-up, login, email verification, and password reset.
- [Testing](testing.md) — `TestClient`, `RefreshDatabase`, all 12 subsystem fakes, and contract tests.
