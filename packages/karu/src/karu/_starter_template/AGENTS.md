# {{app_name}}

{{agents_summary}}

## Project layout

- `app/bootstrap.py`: application options. Everything the app runs is listed here.
- `app/routes/`: route files ({{agents_routes}}).
- `app/handlers/`: request handlers, one module per resource.
- `app/models/`: database models and their policies.
- `app/actions/`: reusable multi-step async functions.
- `app/services.py`: shared services, built once at startup and read with `services()`.
- `app/commands/`: console commands and the schedule.
- `app/jobs/`, `app/events/`, `app/listeners/`: queued jobs, events and listeners.
- `app/database/`: migrations, seeders and factories.
{{agents_frontend_files}}
- `tests/feature/`: feature tests using the `client` fixture from `tests/conftest.py`.
- `tests/test_standards.py`: checks that every file has the standard shape and is used.

## Commands

- Run tests: `uv run pytest`
- Run app commands: `uv run python main.py <command>` (for example `list`, `route:list`, `migrate`, `docs:search <topic>`)
- Lint and format: `uv run ruff check .` and `uv run ruff format .`
- Type check: `uv run ty check`
{{agents_frontend_commands}}

## Conventions

- Read the installed framework docs before using an API — do not guess from other frameworks:
  - Search by topic: `uv run python main.py docs:search "<topic>"`
  - Print docs path: `uv run python -c "from karu.docs import docs_dir; print(docs_dir())"`
  - A hit in `karu-admin.md`, `karu-content.md`, `karu-pages.md` or `karu-teams.md` is an add-on's guide, not a file there: `uv run python -c "from karu.docs import read_doc; print(read_doc('karu-content.md'))"`
- Every model, handler, job and page has one standard shape. Read `.agents/skills/building-modules/SKILL.md` before you add or change a feature, start new files with `uv run python main.py make:<kind> <Name>`, and keep `tests/test_standards.py` passing.
- Keep handlers thin: validate, authorize, act, respond. Use `index`, `create`, `store`, `show`, `edit`, `update` and `destroy`. When an operation does not fit, add a sub-resource module instead of a new verb.
- Put reusable multi-step operations in plain async functions under `app/actions/`.
- List each new command, job, listener, seeder and migration in its package's tuple. The app never scans folders.
- Read the time with `karu.dates.now()` so tests can control it, and read settings in `Services.build` or configuration rather than in handlers.
- Build every UI mobile-first: start CSS from the phone layout and scale up with `min-width` breakpoints, keep zero horizontal overflow at `390×844` and `320×640`, use `>= 44px` primary touch targets and `16px` inputs on phones, and verify UI changes with `uv run python main.py verify --browser` or mobile-viewport Playwright tests.
- Test behavior through HTTP requests with the built-in fakes, and test jobs and listeners directly.

## Skills & Docs Finder

Start with `building-modules` for conventions and `writing-karu-apps` for app wiring, then load the skill matching your task from `.agents/skills/`:

| Area | Skill (`.agents/skills/`) | Bundled guide (`karu.docs`) |
| --- | --- | --- |
| App wiring, routes, middleware, CLI, deploy, monitoring, OpenAPI | `writing-karu-apps` | `getting-started.md`, `structure-and-config.md`, `http-and-routing.md`, `deployment-and-observability.md`, `cli-and-reference.md` |
| Standard file shapes & full module example | `building-modules` (`examples.md`) | `getting-started.md` |
| Queries, migrations, ORM models, factories, seeders | `database-and-models` | `database-and-migrations.md`, `models-and-factories.md` |
| Validation, uploads, sessions, CSRF, cache, rate limits, auth | `validation-and-auth` | `validation-and-security.md`, `authentication.md` |
| Jinja2 views, static files, SEO head/JSON-LD, i18n | `views-and-localization` | `frontend-and-inertia.md`, `theming.md`, `localization.md` |
{{agents_react_skill}}
| WebSockets, Reverb channels, presence, broadcasting | `realtime-and-broadcasting` | `realtime.md` |
| Events, queues, workflows, scheduler, storage, HTTP, mail, notifications, flags, search | `queues-and-integrations` | `async-and-operations.md`, `workflows.md`, `integrations-and-io.md` |
| Pydantic AI agents, streaming chat, saved conversations | `ai-agents` | `ai.md` |
| `TestClient`, `RefreshDatabase`, 13 fakes, contracts | `testing-karu-apps` | `testing.md` |
| Reusable `karu-<name>` packages | `building-packages` (`example.md`) | `structure-and-config.md` |
