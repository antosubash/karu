# {{app_name}}

{{agents_summary}}

## Project layout

- `app/bootstrap.py`: application options. Everything the app runs is listed here.
- `app/routes/`: route files (`web.py`, `api.py`, `channels.py`).
- `app/handlers/`: request handlers, one module per resource.
- `app/models/`: database models and their policies.
- `app/services.py`: shared services, built once at startup and read with `services()`.
- `app/commands/`: console commands and the schedule.
- `app/jobs/`, `app/events/`, `app/listeners/`: queued jobs, events and listeners.
- `app/database/`: migrations, seeders and factories.
{{agents_frontend_files}}
- `tests/feature/`: feature tests using the `client` fixture from `tests/conftest.py`.
- `tests/test_standards.py`: checks that every file has the standard shape and is used.

## Commands

- Run tests: `uv run pytest`
- Run app commands: `uv run python main.py <command>` (for example `list`, `route:list`, `migrate`)
- Lint and format: `uv run ruff check .` and `uv run ruff format .`
- Type check: `uv run ty check`
{{agents_frontend_commands}}

## Conventions

- Read the installed framework docs before using an API. `uv run python -c "from karu.docs import docs_dir; print(docs_dir())"` prints where they are. Do not guess from other frameworks.
- Every model, handler, job and page has one standard shape. Read `.agents/skills/building-modules/SKILL.md` before you add or change a feature, start new files with `uv run python main.py make:<kind> <Name>`, and keep `tests/test_standards.py` passing.
- Keep handlers thin: validate, authorize, act, respond. Use `index`, `create`, `store`, `show`, `edit`, `update` and `destroy`. When an operation does not fit, add a sub-resource module instead of a new verb.
- Put reusable multi-step operations in plain async functions under `app/actions/`.
- List each new command, job, listener, seeder and migration in its package's tuple. The app never scans folders.
- Read the time with `karu.dates.now()` so tests can control it, and read settings in `Services.build` or configuration rather than in handlers.
- Test behavior through HTTP requests with the built-in fakes, and test jobs and listeners directly.

## Skills

Start with `building-modules`, and load the other guides in `.agents/skills/` when you work on their area.
