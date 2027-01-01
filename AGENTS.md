# Karu Framework — Agent Guide

Karu *(கரு)* is a full-stack, async-first Python web framework.

These are the rules for every coding agent, and for people. Keep them here and in [`REVIEW.md`](REVIEW.md). A file for one tool (`CLAUDE.md`, `GEMINI.md`) only imports this one.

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
- `packages/karu-admin/` — The `karu-admin` package, an optional admin panel. It has the version of Karu, its changes go in the main `CHANGELOG.md`, it requires exactly that version (`==`), and every release publishes it. It has its own tests, follows the `building-packages` skill, and uses only Karu's public API.
- `packages/karu-content/` — The `karu-content` package, an optional multi-collection content, Page Builder/Markdown authoring, feeds, and newsletter package. It has the version of Karu, its changes go in the main `CHANGELOG.md`, it requires exactly that version (`==`), and every release publishes it. It has its own tests, follows the `building-packages` skill, and builds on Karu and `karu-pages`.
- `packages/karu-monitor/` — The `karu-monitor` package, an optional in-app activity inspector and health monitor. It has the version of Karu, its changes go in the main `CHANGELOG.md`, it requires exactly that version (`==`), and every release publishes it. It has its own tests, follows the `building-packages` skill, and uses only Karu's public API.
- `packages/karu-pages/` — The `karu-pages` package, an optional drag-and-drop page builder. It has the version of Karu, its changes go in the main `CHANGELOG.md`, it requires exactly that version (`==`), and every release publishes it. It has its own tests, follows the `building-packages` skill, and uses only Karu's public API.
- `packages/karu-teams/` — The `karu-teams` package, optional teams, roles and permissions. It has the version of Karu, its changes go in the main `CHANGELOG.md`, it requires exactly that version (`==`), and every release publishes it. It has its own tests, follows the `building-packages` skill, and uses only Karu's public API.
- `starter/` — Incremental full-stack starter application (living integration fixture from Phase 1 onward).
- `benchmarks/` — Scripts that measure Karu's speed. CI only checks that they run.
- `tests/` — Framework unit, contract, isolation, integration, and benchmark tests.
- `docs/design.md` — The design that every page Karu ships is built on, and which pages follow it.
- `docs/principles.md` — Principles carried over from the reference framework, app structure, and deliberate differences.
- `docs/implementation-plan.md` — Scope, remaining work, architecture, security invariants, and subsystem mapping. Check the scope before adding a feature; integrations with outside services are out.

## Commands

- Install / sync workspace: `uv sync --dev`
- CLI version check: `uv run karu --version`
- Lint: `uv run ruff check .`
- Format check / fix: `uv run ruff format --check .` / `uv run ruff format .`
- Type check: `uv run ty check packages/karu/src packages/karu-admin packages/karu-content packages/karu-monitor packages/karu-pages packages/karu-teams tests starter`
- Run all tests: `uv run pytest -n 4` (build the starter frontend first, see below)
- Build the starter frontend: `pnpm --dir starter install --frozen-lockfile && pnpm --dir starter run build`
- Run the starter app: copy `starter/.env.example` to `starter/.env` and run `uv run karu key:generate --env-file starter/.env` once. Then `uv run python starter/main.py migrate` and `uv run python starter/main.py serve`
- Run the documentation tests: `uv run pytest -m docs`
- Compare the speed of a change: `uv run python benchmarks/request_cpu.py --save before.json`, then `--compare before.json`

## Test Setup

- Without the built starter frontend, the tests in `tests/frontend/test_starter_frontend.py` fail on a missing Vite manifest.
- Tests that need PostgreSQL, Redis, S3 or a mail server are skipped unless their `KARU_TEST_*` variables are set, so a local pass doesn't cover them. `.github/workflows/ci.yml` has the services and values CI uses.
- Warnings are errors, and tests run in random order.
- The skills in `starter/.agents/skills/` and `packages/karu/src/karu/_starter_template/.agents/skills/` must stay identical.

## Which Tests to Run

- **Only documentation changed** (guides, READMEs, skills): the documentation tests. CI runs only these too.
- **Code changed:** while you work, the test files of the part you change. Run all tests once, before you open the pull request, and after that only what a fix touches.
- **UI changed** (templates, CSS, React/Inertia pages, or package UIs): run the matching `tests/e2e/` browser tests (and `python main.py verify --browser` where applicable) at mobile (`390×844` / `320×640`) and desktop viewports.
- CI runs everything for a code change, everything but the browser tests when only tests changed, and always everything on `main` and for a pull request based on another one. The rules are in the `scope` job of `.github/workflows/ci.yml`.
- Mark a test that reads a guide, README or skill with `@pytest.mark.docs`, or CI skips it for a documentation change.

## Conventions

- Do things Python's way. Follow the conventions of the language and its ecosystem (PEPs, standard library and packaging idioms) instead of copying the habits of the reference framework.
- Target **Python 3.12+** using PEP 695 generics and `type` aliases; keep I/O APIs consistently `async def`.
- Use runtime class arguments (e.g., `karu.builder(registrar, Checks)`, `karu.services_of(Services)`, `auth.user(User)`), never erased type aliases.
- Read current time via `karu.dates.now()` (backed by the scope's controllable `Clock`), never `datetime.now()` directly.
- Never use `random` for security-sensitive values or bare `assert` in production source (`packages/karu/src`).
- Keep source modules focused and under ~600 lines; split cleanly by responsibility.
- Ship corresponding fakes in `karu.testing` and reusable contract tests in `karu.testing.contracts` alongside every subsystem.
- Keep application wiring explicit in `bootstrap.py`; avoid hidden global registries.
- **Page design:** [`docs/design.md`](docs/design.md) is the foundation for every page Karu ships: layout, navigation per screen size, parts and the kolam. Build new pages on it, and move an old page onto it when you change its layout.
- **Mobile-first UI:** Every UI we build — Jinja views, Inertia/React pages, companion packages (`karu-admin`, `karu-content`, `karu-monitor`, `karu-pages`, `karu-teams`), error/verify pages, and sample apps — must be designed mobile-first. Write base styles for the phone layout and scale up with `min-width` media queries (never desktop-only layouts or `max-width`-only retrofits). Include `<meta name="viewport" content="width=device-width, initial-scale=1">` (plus `viewport-fit=cover` for app shells), guarantee zero horizontal overflow at `390×844` and `320×640` (`document.documentElement.scrollWidth <= window.innerWidth`), keep phone edge margins (`>= 16px`), `>= 44px` primary touch targets, and `>= 16px` form inputs on phones, and adapt wide tables/toolbars/code blocks so they wrap or scroll within their container. Ship Playwright mobile-viewport E2E tests (using `assert_mobile_first` in `tests/browser_helpers.py` or `karu.verify --browser`) alongside every UI feature or package.

## Pull Requests

- Keep each pull request small and about one thing.
- Title it as a conventional commit, such as `fix(queue): ...`.
- **Every pull request** — code, docs, tests, config, or CI — must be reviewed against [`REVIEW.md`](REVIEW.md) before opening and before merging. Never merge a pull request until its final diff has passed a clean [`REVIEW.md`](REVIEW.md) review with its summary posted as a PR comment.
- Never publish a release without the maintainer's go-ahead.
- New `CHANGELOG.md` entries go under `[Unreleased]`. The release workflow moves them under the number and date of the release, and stops if there is nothing to release.
- Releases are patch releases unless the maintainer names another bump. Run the release workflow with its default, `patch`, and don't write a changelog section, guide or dependency minimum that needs any other number. PyPI never takes a file name twice, so a number that was once published stays used: the workflow lists them and skips them.

## Review and Ship

Do this for **every** pull request (code, docs, tests, config, or CI), without waiting to be asked:

1. **Read [`REVIEW.md`](REVIEW.md) and review before opening.** Review the full diff against the base branch (`origin/main` by default) and the surrounding code using [`REVIEW.md`](REVIEW.md). Use a separate reviewer subagent (with fresh context) or your tool's code review command when available, and judge every finding strictly by [`REVIEW.md`](REVIEW.md); if neither is available, read `git diff origin/main...HEAD` (or `git diff <base>...HEAD` for a stacked PR) and the code around each change yourself.
2. **Fix and repeat rounds as needed.** Fix every Important finding (and every other instance of the same bug), run the checks under [Commands](#commands) that apply, and repeat the review rounds as [`REVIEW.md`](REVIEW.md) specifies (at most three rounds) until a round reports no Important findings.
3. **Open or update the pull request and post the review summary.** Open the pull request, wait for every CI check to pass, and mark it ready for review. Post a comment on the pull request summarizing the [`REVIEW.md`](REVIEW.md) review (round number, Important findings fixed or plainly that none were found, and any Nits or Pre-existing notes — never posting details of an unfixed security hole, per [`REVIEW.md`](REVIEW.md)).
4. **Re-review follow-up commits before merging.** If any commit is pushed after opening (for example, to fix CI, address feedback, or resolve a rebase) or you are merging an existing pull request, review the new or unreviewed diff against [`REVIEW.md`](REVIEW.md), fix any Important findings and repeat until clean (per step 2), and post the updated review summary comment on the pull request before merging.
5. **Squash merge** only after the final diff has a clean [`REVIEW.md`](REVIEW.md) review summary posted on the pull request and every CI check is green. For now this needs no approval, also for changes to login or security, stored data or migrations, and CI or release workflows.

For a stack of pull requests, review each one on its own diff and post its [`REVIEW.md`](REVIEW.md) review summary on each PR, then merge the stack as one: point the top one at `main`, squash merge it, and close the others with a link to it.

## Choosing a Model

If your tool lets you pick a model, for itself or for a subagent, pick by what the work needs, not the strongest one for everything. The Claude models are examples of each size.

| Size | For | Example |
| --- | --- | --- |
| Small | searches, lookups and mechanical edits | Haiku |
| Medium, the default | ordinary features, fixes, tests, docs and reviews | Sonnet |
| Strongest | architecture and design, security, concurrency, stored data and migrations, and problems the medium one couldn't solve | Opus |
