# Karu Framework — Agent Guide

Karu *(கரு)* is a full-stack, async-first Python web framework.

Karu follows a reference framework, linked in [`README.md`](README.md), for features, structure, vocabulary, and defaults. Do not name it anywhere else in this repository. Read [`docs/principles.md`](docs/principles.md) before designing or changing a feature, and record any deliberate difference there.

## Architecture: Hybrid ("Karu Spine + Best-in-Class Engines")

- Build the cohesive Karu spine (`App`, `Options`, `Package`, `Registrar`, `UnitScope`, fail-fast startup validation, ergonomics, and test fakes) cleanly on stdlib `asyncio` + `contextvars`.
- **Strict library boundaries & zero global singletons:**
  - **HTTP / ASGI / WS:** Own pure ASGI 3.0 `Kernel` (with full `lifespan`), custom `Router`, `HandleCORS` (fail-fast on `allow_credentials=True` with `*`/empty origins), `TrustHosts`, SSE, and `/storage`. Use Starlette **only** for stateless primitives (`Headers`, `MutableHeaders`, `QueryParams`, `FormData`, `URL`, `UploadFile`, `FormParser`, `MultiPartParser`, `FileResponse`, `WebSocket`, `cookie_parser`; `MultiPartException` is caught and mapped to Karu errors at the `web/form.py` boundary). **Never** use `BaseHTTPMiddleware`, `StaticFiles`, `CORSMiddleware`, `TrustedHostMiddleware`, or Starlette's `Router`. Run `uvicorn[standard]` with `proxy_headers=False`.
  - **Zero global state:** Every unit of work runs in an isolated `ContextVar` `UnitScope` (`__slots__`) with separate `_tx_scope` and copy-on-write `_log_attrs`. **Never** call `structlog.configure()`, `structlog.contextvars.*`, `dotenv.load_dotenv()`, or `trace.set_tracer_provider()`.
  - **SQL, pools & DDL:** SQLAlchemy Core + local Alembic `Operations(MigrationContext.configure(sync_conn))` inside `run_sync` *(never global `alembic.op`)*. Open SQLAlchemy ORM sessions with `db.session()`, never with your own `AsyncSession` or `sessionmaker`.
  - **Validation & JSON:** Pydantic v2 (`pydantic-core`, Rust) beneath a thin Karu facade (`SecretStr`, fail-closed `Encrypted[T]`, `html_safe_json_dumps()`). Use Pydantic's `MISSING` for omitted keys.
  - **AI:** Pydantic AI agents, unwrapped, behind the optional `karu[ai]` extra. Only `karu.ai` and its test helpers import `pydantic_ai`, and never when `karu` itself is imported (`TYPE_CHECKING` imports are fine).
  - **Views / HTTP / Crypto / Hash / Logs / Storage / CLI:** Sync Jinja2 (`enable_async=False`), `httpx2`, `cryptography` (HKDF-SHA256 + AES-256-GCM AAD), bounded-pool `argon2-cffi`, per-`App` `structlog.wrap_logger()`, `obstore`, `click`, `rich`.

- **Own code or a package:** own the spine. For everything else, look in this order: the standard library, a package Karu already installs, a new package that passes the checks in [`docs/principles.md`](docs/principles.md#own-code-or-a-package), and only then our own code. Don't wrap a package only to rename it.

## Workspace Layout

- `packages/karu/src/karu/` — Core `karu` framework package and CLI entrypoint.
- `packages/karu-admin/` — The `karu-admin` package, an optional admin panel. It has its own version, `CHANGELOG.md` and tests, follows the `building-packages` skill, and uses only Karu's public API.
- `starter/` — Incremental full-stack starter application (living integration fixture from Phase 1 onward).
- `benchmarks/` — Scripts that measure Karu's speed. CI only checks that they run.
- `tests/` — Framework unit, contract, isolation, integration, and benchmark tests.
- `docs/principles.md` — Principles carried over from the reference framework, app structure, and deliberate differences.
- `docs/implementation-plan.md` — Scope, remaining work, architecture, security invariants, and subsystem mapping. Check the scope before adding a feature; integrations with outside services are out.

## Commands

- Install / sync workspace: `uv sync --dev`
- CLI version check: `uv run karu --version`
- Lint: `uv run ruff check .`
- Format check / fix: `uv run ruff format --check .` / `uv run ruff format .`
- Type check: `uv run ty check packages/karu/src packages/karu-admin tests starter`
- Run all tests: `uv run pytest -n 4`
- Run the documentation tests: `uv run pytest -m docs`
- Compare the speed of a change: `uv run python benchmarks/request_cpu.py --save before.json`, then `--compare before.json`

## Which Tests to Run

- **Only documentation changed** (guides, READMEs, skills): the documentation tests. CI runs only these too.
- **Code changed:** while you work, the test files of the part you change. Run all tests once, before you open the pull request, and after that only what a fix touches.
- CI runs everything for a code change, everything but the browser tests when only tests changed, and always everything on `main` and for a pull request based on another one. The rules are in the `scope` job of `.github/workflows/ci.yml`.
- Mark a test that reads a guide, README or skill with `@pytest.mark.docs`, or CI skips it for a documentation change.

## Conventions

- Target **Python 3.12+** using PEP 695 generics and `type` aliases; keep I/O APIs consistently `async def`.
- Use runtime class arguments (e.g., `karu.builder(registrar, Checks)`, `karu.services_of(Services)`, `auth.user(User)`), never erased type aliases.
- Read current time via `karu.dates.now()` (backed by the scope's controllable `Clock`), never `datetime.now()` directly.
- Never use `random` for security-sensitive values or bare `assert` in production source (`packages/karu/src`).
- Keep source modules focused and under ~600 lines; split cleanly by responsibility.
- Ship corresponding fakes in `karu.testing` and reusable contract tests in `karu.testing.contracts` alongside every subsystem.
- Keep application wiring explicit in `bootstrap.py`; avoid hidden global registries.

## Pull Requests

- Keep each pull request small and about one thing.
- Review it as [`REVIEW.md`](REVIEW.md) says: one full review, at most three rounds, and only Important findings block.
- Wait for the maintainer's approval before merging a change to login or security, stored data or migrations, or CI and release workflows. Squash merge the rest once the review is done and every check is green.
- Never publish a release without the maintainer's go-ahead.
