# Rules for this project

These rules are for people and coding agents. If a rule has to be broken, say so and why in the pull request.

## Project

- **Goal:** Build Karu *(கரு)*, a full-stack, async-first Python 3.12+ web framework modeled on the reference framework linked in [`README.md`](README.md) that pairs a cohesive Karu spine (`App`, `Options`, `Package`, `Registrar`, `UnitScope`, pure ASGI 3.0 `Kernel` with `lifespan` and `asgi_middleware`, custom `Router`, and fail-fast startup validation) with best-in-class Python engines (Starlette primitives and pure-ASGI middleware, SQLAlchemy Core & ORM, Alembic, Pydantic v2, Jinja2, Inertia v3 + React + Vite + Tailwind, `httpx2`, `cryptography`, `argon2-cffi`, `structlog`, `obstore`, `click`, and optional `pydantic-ai`).
- **Out of scope:** Hosted proprietary SaaS integrations (SMS, Slack, Amazon SQS, Amazon SES, Resend, Meilisearch, Typesense, Turbopuffer, MySQL, Echo client compatibility), Starlette's `BaseHTTPMiddleware` (breaks streaming and `ContextVar` isolation), opinionated domain UIs or domain tables in `karu` core (those belong in [`antosubash/karu-contrib`](https://github.com/antosubash/karu-contrib)), and product-specific business logic (belongs in `app/`). See [`docs/architecture.md`](docs/architecture.md#scope).
- **Rule for new requests:** Every core feature works locally on one machine with Python and SQLite or PostgreSQL and zero external services, **and** scales cleanly across multiple nodes with first-class PostgreSQL, Redis, and S3-compatible object storage without rewriting app code. No core feature requires a proprietary SaaS account (`karu[ai]` is the one exception, requiring a local or provider model). Feature- or domain-specific `Package` modules belong in `karu-contrib` and must use only `karu`'s public API; when a framework hook is missing, land the general-purpose primitive in `karu` first.
- **Language and version:** Python 3.12+ (`>=3.12`), plus TypeScript 7 / Node.js 22 (`pnpm`) for the `starter/` Inertia + React + Vite frontend.
- **Database:** SQLite (`aiosqlite`) and PostgreSQL (`psycopg`, including read replicas and advisory locks) via SQLAlchemy Core, SQLAlchemy ORM (`db.session()`), and local Alembic `Operations`.
- **Commands to install, lint, check types, test and run:**
  - Install: `uv sync --dev` (and `pnpm --dir starter install --frozen-lockfile && pnpm --dir starter run build`)
  - Format / lint: `uv run ruff format --check .`, `uv run ruff check .`, and `uv run pytest tests/quality/test_maintainability_invariants.py`
  - Check types: `uv run ty check packages/karu/src tests starter` (and `pnpm --dir starter run types:check`)
  - Test: `uv run pytest -n 4` (or `uv run pytest -m docs` for documentation-only changes)
  - Run: `uv run python starter/main.py migrate && uv run python starter/main.py serve`

## Scope

1. Build only what the goal covers (see [`docs/architecture.md`](docs/architecture.md#scope) and Core vs. Contrib in [`docs/principles.md`](docs/principles.md#core-vs-contrib)). If a request is out of scope, stop and ask.
2. Finish one feature before starting the next. A feature is finished when `starter/` (or the matching `karu-contrib` package) uses it, its fake and contract tests exist in `karu.testing`, bundled guides in `packages/karu/src/karu/docs/` are updated, all checks pass, and benchmarks have been checked — not when its code is merely merged.
3. Add a setting only when two real uses need different values. Give it a safe default.
4. Support both SQLite and PostgreSQL for every database feature, and run every database test on both (PostgreSQL tests run when `KARU_TEST_*` variables are set and in CI).

## Own code or a package

5. Own only what makes Karu Karu: the app spine (`App`, `Options`, `Package`, `Registrar`, `UnitScope`), routing, wiring, and how the parts fit together. For everything else — especially security, protocols, file formats, and standard ASGI middleware — look in this order: Python standard library, a package Karu already installs used as fully as possible (including Starlette's pure-ASGI middleware such as `GZipMiddleware` and `HTTPSRedirectMiddleware` via `Options.asgi_middleware` / `Registrar.asgi_middleware()`), a new package, and only then our own code (when no installed package fits or when Karu must enforce a stricter security or boot-time invariant, keeping any wrapper as thin as possible).
6. Add a package only if it solves a hard problem or replaces a large part of our code, is widely used, released in the last 12 months, backed by more than one person or an organization, works with async Python and Karu's no-globals rule, has a permissive license with few dependencies, and lives in an optional extra unless every app needs it. Record each new package and the reason in [`docs/principles.md`](docs/principles.md#own-code-or-a-package).
7. Choose and settle the data layer (`db.session()`, SQLAlchemy Core, and `orm` conventions) before building login, search, or validation on it.
8. Use a package's own API (for example `pydantic`, `sqlalchemy`, `starlette.middleware`, `pydantic_ai`, `standardwebhooks`). Don't wrap it only to rename it.

## Design

9. Keep zero global or node-local mutable state. Every unit of work (request, job, command, scheduled task, test) runs in an isolated `ContextVar` `UnitScope` (`__slots__`) with separate `_tx_scope` and copy-on-write `_log_attrs`. Never call `structlog.configure()`, `structlog.contextvars.*`, `dotenv.load_dotenv()`, or `trace.set_tracer_provider()`. Shared or durable state (sessions, caches, rate limits, locks, queues, workflows, runtime settings, and live broadcasts) lives in shared backing storage when scaling across nodes so web and worker nodes run without sticky sessions.
10. Keep all application wiring explicit and centralized in `app/bootstrap.py` (`Options`). Karu never scans directories to discover code. Report every startup problem at once, before the first request.
11. Refuse or warn about anything that isn't understood: settings, options, input fields, unknown keys, and names. Never ignore it silently.
12. When the same kind of problem appears a second time, fix it in the core and add a check (such as an invariant test in `tests/quality/test_maintainability_invariants.py`) that covers every place.
13. Put a guarantee in the layer that can enforce it. For example: fail-closed policies (`Decision | bool`, raising `TypeError` on `None`), `orm.TenantOwned` query scoping, `Encrypted[T]` refusing JSON encoding, boot-time validation of `HandleCORS.validate()`, `asgi_middleware` (rejecting `BaseHTTPMiddleware` subclasses), and `multi_node_problems()` in `APP_CLUSTER=true` / `SERVER_WORKERS > 1`, database constraints and atomic claims, and symlink-safe `dir_fd` + `O_NOFOLLOW` local storage.
14. When a change handles a secret or private field, check every way out: responses, `orm.HIDDEN`, `Encrypted[T]`, `SecretStr`, `structlog` scrubbing (`log_secret_keys`), traces, error pages, queues, live connections, and admin screens.
15. When a login ends (logout, session invalidation, or password change), end everything that was opened with it — including live WebSocket connections via `broadcast.disconnect_user(user)`.
16. Reuse the shared page design ([`docs/design.md`](docs/design.md)), theme, localization (`locales/`), time zones, mobile-first phone layout (`390×844` and `320×640`, zero horizontal overflow, `>= 44px` primary touch targets, `>= 16px` phone inputs), expired-login handling, and conflict messages across every page Karu and `karu-contrib` ship.
17. Follow Python's naming and packaging conventions (PEPs and stdlib idioms). Name files and tests after their subject, never after a phase, round, or ticket. Comments explain a non-obvious *why*, not *what*.

### Multi-node, Core vs. Contrib & Runtime Defaults

- **Starts on one node, scales cleanly across many:** Every feature works locally on one machine with SQLite or PostgreSQL and zero external services, and scales horizontally across multiple nodes with first-class `karu[postgres]`, `karu[redis]`, and `karu[storage]` (S3-compatible via `obstore`) without rewriting app code.
- **Fail-fast cluster boot validation (`APP_CLUSTER` / `SERVER_WORKERS > 1`):** `multi_node_problems()` rejects process-local and host-local drivers (`memory`/`file` cache or sessions, `memory` queues/features/settings, `local` broadcast, and SQLite `DB_URL`), warns on `cluster.local_storage`, checks `has_local_locks(..., cluster=True)`, and requires Redis pub/sub scaling for multi-worker Reverb.
- **Cross-node coordination & resilience:** `SettingsManager` invalidates peer TTL snapshots via a shared cache version key on `set()`/`reset()`; scheduled work uses `on_one_server` / `without_overlapping` over shared locks; PostgreSQL read replicas automatically cool down (`replica_cooldown=30.0`) and fall back to `primary_engine` on `ConnectionLostError` / `is_database_away()`; `serve` runs Uvicorn with `proxy_headers=False` until trusted proxies are configured.
- **Isolated `App` instances & safe retries:** Any number of `App` instances can run side by side in the same process (`two_apps`) with isolated `UnitScope`, logger, metrics, tracing, and DB pools, so tests run in parallel. `BackgroundUnit` drops the live ASGI `Request` and `_tx_scope`. Auto-retry once on connection acquisition and safe reads outside transactions; never silently replay ambiguous writes unless marked idempotent. Read current time via `karu.dates.now()` (backed by the scope's controllable `Clock`), never `datetime.now()` directly.
- **Core vs. Contrib boundary:** `karu` core never imports `karu_contrib` at runtime and never ships opinionated domain UIs or domain tables. `karu-contrib` modules use only `karu`'s public API (never `karu._*`), never eagerly import submodules in `karu_contrib/__init__.py`, and pass `contract_package()`.

## Tests

18. Every bug fix has a test that fails without the fix.
19. Every subsystem has a fake in `karu.testing` and reusable contract tests in `karu.testing.contracts` (including `two_apps` multi-node contracts such as `contract_cross_node_sessions`, `contract_cross_node_settings`, `contract_cross_node_schedule`, and `contract_cross_node_queue`). All drivers pass one shared set of contract tests.
20. Test bad input as well as good input: blank, wrong type, unknown fields, too long, too large, cancelled tasks, and concurrent requests.
21. Isolate every test's database, app, and state so tests can run in parallel (`pytest -n 4`) and in random order (`pytest-randomly`) with warnings treated as errors (`filterwarnings = ["error"]`).
22. Test the examples, CLI commands, and symbol references in the guides and skills (`pytest -m docs`, `test_docs_and_packaging.py`, `test_docs_symbol_resolution.py`). Keep `starter/.agents/skills/` and `packages/karu/src/karu/_starter_template/.agents/skills/` identical.
23. Measure the speed of a plain request (`uv run python benchmarks/request_cpu.py --save before.json`, then `--compare before.json`) when changing hot paths or adding features. Profile before optimizing.
24. Test queues, workflows, schedules, sessions, settings, and realtime with concurrent workers, retries, cancelled tasks, crash/recovery paths, and multi-node (`two_apps`) contracts; verify UI changes at mobile (`390×844`, `320×640`) and desktop viewports with Playwright E2E tests (`assert_mobile_first`) or `python main.py verify --browser`.

## Pull requests and reviews

25. Make each pull request about one thing and small enough to read in one sitting, titled as a conventional commit (e.g., `fix(queue): ...`). Agree on a written plan before a feature that needs several PRs.
26. Review every pull request — code, docs, tests, config, or CI — in full against [`REVIEW.md`](REVIEW.md) before opening and before merging. Post the review summary as a PR comment.
27. Only Important findings block a merge: wrong results, crashes/hangs/lost or repeated work, weaker security, lost stored data or broken existing databases, undocumented breaking changes to a public API or default, a broken rule from this file or `AGENTS.md`, copied logic that can drift, or a mobile-first UI / accessibility defect defined in [`REVIEW.md`](REVIEW.md).
28. Fix every Important finding and every other case of the same bug. Review at most three rounds, and in rounds two and three only what changed.
29. If Important findings remain after three rounds, stop patching. Rethink the approach, split the pull request, or drop the feature.
30. Squash merge only when the final diff has a clean [`REVIEW.md`](REVIEW.md) review summary posted on the pull request and every CI check is green.
31. Never describe an unfixed security hole in a public issue, comment, or pull request. Tell the maintainer privately.

## Working in parallel

32. Write the shared interfaces, protocols, and standards before splitting the work.
33. Give each agent its own files. Name one owner for every shared file.
34. Record user-facing changes under `[Unreleased]` in `CHANGELOG.md` (keeping entries concise and scoped so parallel PRs merge cleanly).
35. Use a small model for searches and mechanical edits, a medium one by default, and the strongest for architecture/design, security, concurrency, and stored data/migrations.
36. Record deliberate differences from the reference framework and package approvals in [`docs/principles.md`](docs/principles.md), and scope/invariants in [`docs/architecture.md`](docs/architecture.md). Read them before proposing a change.

## Releases

37. Publish only when the maintainer gives the go-ahead.
38. Releases are patch bumps by default unless the maintainer names another bump. Never write a coming version number in guides or dependency floors.
39. Verify build, packaging, docs, typing, and tests in normal CI (`ci.yml`), and let `release.yml` move `[Unreleased]` entries under the release version and date (stopping if there is nothing to release).
40. Before a release, verify upgrading an existing app with data and migrations, and confirm `karu new` scaffolds pass standalone checks.
41. After a release, build sample apps from the published packages and guides only. Report problems in one list, then group the fixes by the files they touch.

## Language rules (Python 3.12+ & TypeScript)

- **Hard 600-line file cap:** Every production Python source file under `packages/karu/src/karu/` must be **≤ 600 lines**, enforced automatically by `tests/quality/test_maintainability_invariants.py`. Split modules cleanly by responsibility.
- **Python Formatter & Linter:** `ruff format` (`line-length = 100`, `target-version = "py312"`) and `ruff check` with rules `E`, `W`, `F`, `I`, `N`, `UP`, `B`, `S`, `SIM`, `C4`, `RET`, `PTH`, `PIE`, `RUF` (checked via `uv run ruff format --check .` and `uv run ruff check .`).
- **Python Type checker:** `ty` (`uv run ty check packages/karu/src tests starter`) with PEP 695 generics and `type` aliases; use runtime class arguments (`karu.builder(registrar, Checks)`, `karu.services_of(Services)`, `auth.user(User)`), never erased type aliases.
- **JS / TypeScript Type checker (`starter/tsconfig.json`):** TypeScript 7 (`strict: true`, `isolatedModules: true`, `noEmit: true`) checked via `pnpm --dir starter run types:check`.
- **Error handling:**
  - Use typed exceptions for expected HTTP/domain errors (idiomatic Python, per [`docs/principles.md`](docs/principles.md#deliberate-differences)).
  - Collect and report all startup/wiring validation errors together before accepting requests (Rule 10).
  - Never ignore unknown configuration keys, options, or unmapped input fields silently (Rule 11).
- **Async code:**
  - Keep I/O APIs consistently `async def`; keep blocking work (such as password hashing via bounded-pool `argon2-cffi`) off the event loop; release held resources when tasks are cancelled.
  - Use sync Jinja2 (`enable_async=False`) as documented in [`docs/architecture.md`](docs/architecture.md).
- **Banned functions & patterns:**
  - *Enforced via `tests/quality/test_maintainability_invariants.py` & Ruff:* `alembic.op` (use local `Operations`), `sqlalchemy.orm` outside approved ORM/session modules (open sessions with `db.session()`), `pickle` (JSON-only serialization), `hashlib.sha1`, Starlette's `BaseHTTPMiddleware` (also rejected at boot by `asgi_middleware`), constructing `httpx2.AsyncClient` without `active_http_fake`/`resolve_http_transport`, bare `assert` in production source (`packages/karu/src`), and `random` for security-sensitive values.
  - *Enforced via `AGENTS.md` & code review:* `datetime.now()` / `datetime.utcnow()` directly (use `karu.dates.now()`), global state (`structlog.configure()`, `structlog.contextvars.*`, `dotenv.load_dotenv()`, `trace.set_tracer_provider()`), raw `AsyncSession`/`sessionmaker`, and eager imports of optional extras (tested by `test_base_import_does_not_pull_optional_extras`; pure-Python event types such as `karu.ai.AIUsageRecorded` may be exported eagerly without importing the optional dependency).
