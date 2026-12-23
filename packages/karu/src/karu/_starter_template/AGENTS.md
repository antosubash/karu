# {{app_name}}

A full-stack Karu application with an Inertia, React, TypeScript and Tailwind frontend.

## Project layout

- `app/bootstrap.py`: application options. Everything the app runs is listed here.
- `app/routes/`: route files (`web.py`, `api.py`, `channels.py`).
- `app/handlers/`: request handlers, one module per resource.
- `app/models/`: database models and their policies.
- `app/services.py`: shared services, built once at startup and read with `services()`.
- `app/commands/`: console commands and the schedule.
- `app/jobs/`, `app/events/`, `app/listeners/`: queued jobs, events and listeners.
- `app/database/`: migrations, seeders and factories.
- `resources/js/pages/`: Inertia React pages.
- `tests/feature/`: feature tests using the `client` fixture from `tests/conftest.py`.

## Commands

- Run tests: `uv run pytest`
- Run app commands: `uv run python main.py <command>` (for example `list`, `route:list`, `migrate`)
- Lint and format: `uv run ruff check .` and `uv run ruff format .`
- Type check: `uv run ty check` and `pnpm run types:check`
- Build frontend assets: `pnpm run build`

## Conventions

- Read the installed framework docs before using an API. `uv run python -c "from karu.docs import docs_dir; print(docs_dir())"` prints where they are. Do not guess from Laravel or other Python frameworks.
- Check sibling files first and follow the patterns already in the app.
- Keep handlers thin: validate, authorize, act, respond. Use `index`, `create`, `store`, `show`, `edit`, `update` and `destroy`. When an operation does not fit, add a sub-resource module instead of a new verb.
- Put reusable multi-step operations in plain async functions under `app/actions/`.
- List each new command, job, listener, seeder and migration in its package's tuple. The app never scans folders.
- Read the time with `karu.date.now()` so tests can control it, and read settings in `Services.build` or configuration rather than in handlers.
- Test behavior through HTTP requests with the built-in fakes, and test jobs and listeners directly.

## Skills

Load the matching guide in `.agents/skills/` before working on an area: `writing-karu-apps`, `database-and-models`, `validation-and-auth`, `queues-and-integrations`, `inertia-frontend` or `testing-karu-apps`.
