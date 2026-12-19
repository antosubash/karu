# Karu Framework — Agent Guide

Karu *(கரு)* is a full-stack, async-first Python web framework inspired by Laravel for Go.

## Architecture: Hybrid ("Karu Spine + Best-in-Class Engines")

- Build the cohesive Karu spine (`App`, `Options`, `Package`, `Registrar`, `ContextVar` scopes, fail-fast startup validation, ergonomics, and test fakes) cleanly on stdlib `asyncio` + `contextvars`.
- **Leverage battle-tested engines** rather than reinventing low-level plumbing:
  - **HTTP / ASGI / WS:** Starlette low-level ASGI primitives + `uvicorn` / `granian` *(never wrap FastAPI or Django)*.
  - **SQL, pools & DDL:** SQLAlchemy Core + Alembic `op` / `batch_alter_table` *(never expose SQLAlchemy ORM sessions, identity maps, or lazy loading)*.
  - **Validation:** Pydantic v2 (`pydantic-core`, Rust) beneath a thin Karu facade (`Sometimes[T]` via `model_fields_set`, async DB rules, error bags).
  - **Views / HTTP / Crypto / Hash / Logs / Storage / CLI:** Jinja2, `httpx`, `cryptography`, `argon2-cffi`, `structlog`, `obstore`, `click`, `rich`.
- **Zero global state:** Every request, job, command, scheduled task, workflow step, and test client runs in an isolated `ContextVar` scope so multiple `App` instances run concurrently in parallel tests.

## Workspace Layout

- `packages/karu/src/karu/` — Core `karu` framework package and CLI entrypoint.
- `starter/` — Full-stack starter application skeleton (populated in Phase 4).
- `tests/` — Framework unit and integration tests.
- `docs/implementation-plan.md` — Master architecture, subsystem mapping, and Phase 0–8 roadmap.

## Commands

- Install / sync workspace: `uv sync --dev`
- CLI version check: `uv run karu --version`
- Lint: `uv run ruff check .`
- Format check / fix: `uv run ruff format --check .` / `uv run ruff format .`
- Type check: `uv run ty check packages/karu/src tests`
- Run tests: `uv run pytest`

## Conventions

- Target **Python 3.12+** using PEP 695 generics and `type` aliases; keep I/O APIs consistently `async def`.
- Read current time via `karu.date.now()` (backed by the scope's controllable `Clock`), never `datetime.now()` directly.
- Keep source modules focused and under ~300 lines; split cleanly by responsibility.
- Ship corresponding fakes in `karu.testing` alongside every subsystem.
- Keep application wiring explicit in `bootstrap/app.py`; avoid hidden global registries.
