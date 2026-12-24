# Karu (கரு)

> [!WARNING]
> **Experimental project:** Karu is an active experiment exploring a full-stack web framework architecture in Python. APIs and internals may change without notice, and it is **not** intended for production use.

**Karu** *(Tamil: கரு — "core, kernel, essence")* is a full-stack, async-first Python web framework inspired by [Laravel](https://github.com/laravel/go-framework).

Karu pairs a cohesive, zero-global-state application spine with best-in-class Python engines so you get a unified full-stack developer experience without reinventing battle-tested infrastructure.

## Core Principles

- **Zero global state & no hidden singletons** — Each HTTP request, queued job, console command, scheduled task, and test client runs inside an isolated `ContextVar`-backed `UnitScope` with separate `_tx_scope` and copy-on-write log attributes. Karu never calls `structlog.configure()`, `trace.set_tracer_provider()`, or `load_dotenv()`.
- **Explicit wiring** — `bootstrap.py` returns an `Options` object declaring routes, middleware, drivers, migrations, seeders, commands, schedule, listeners, jobs, ticks, packages, and services. Startup collects every configuration and registration error at once into a single `StartupError` and fails fast.
- **Strict hybrid ecosystem boundary** — Rather than rewriting low-level plumbing from scratch or leaking framework globals, Karu builds its spine over carefully bounded engines:
  - **HTTP / ASGI / WebSockets:** Pure ASGI 3.0 `Kernel` (with full `lifespan`), custom `Router`, `HandleCORS`, `TrustHosts`, and SSE. Starlette is restricted strictly to stateless primitives (`Headers`, `MutableHeaders`, `URL`, `UploadFile`, `FormParser`, `MultiPartParser`, `FileResponse`, `WebSocket`) — never `BaseHTTPMiddleware` or `StaticFiles`. Built-in `serve` uses `uvicorn[standard]` with `proxy_headers=False` (Granian can be used as an external ASGI deployment server).
  - **SQL, pools & DDL:** SQLAlchemy Core + local Alembic `Operations` / `batch_alter_table` *(never SQLAlchemy ORM or global `alembic.op`)* with `psycopg` and `aiosqlite`.
  - **Validation & JSON:** Pydantic v2 (`pydantic-core`, Rust) with single-pass JSON transforms, `Sometimes[T]`, and `html_safe_json_dumps()`.
  - **Views, HTTP client, logs, crypto, storage, CLI:** Jinja2 (sync `enable_async=False`), `httpx`, per-`App` `structlog.wrap_logger()`, `cryptography` (HKDF-SHA256 + AES-256-GCM with AAD), bounded-pool `argon2-cffi`, `obstore`, `click`, `rich`.
- **Stateless `@dataclass` ORM & forward-only migrations** — Plain dataclass models with optional lightweight `model.Model` loaded-relation/connection state, immutable query builder, fluent `schema.Blueprint` with SQLite table-rebuild emulation, and read/write replica routing with sticky writes.

## Quickstart

Scaffold a full-stack Karu + Inertia v3 + React + Vite + Tailwind app:

```bash
uvx karu new my-app              # or `uv run karu new my-app --dir=..` from a source checkout
cd my-app
uv sync
pnpm install && pnpm run build   # skip for --api / --ssr
uv run python main.py migrate
uv run python main.py serve
uv run pytest
```

When run from PyPI (`uvx karu new`), `karu new` installs `karu` from PyPI. When run from a local
checkout, it points `[tool.uv.sources]` at that checkout (override with `--karu-source=pypi`,
`--karu-source=<path>`, or `--karu-source=git+<url>[@<rev>]`). Pick extras with
`--db=sqlite|postgres` and `--redis`; `--api` / `--ssr` scaffold pure-Python apps.

Inspect and search the version-matched documentation bundled inside `karu.docs`:

```python
from karu.docs import docs_dir, list_docs, read_doc, search_docs

print(docs_dir())
print(list_docs())
print(read_doc("documentation.md"))
print(search_docs("workflow"))
```

Standalone CLI utilities (no app instance required):

```bash
uv run karu --version
uv run karu list
uv run karu info
uv run karu key:generate --show
uv run karu docs:search workflow
```

## Workspace Commands

```bash
uv sync --frozen --dev
uv run karu --version
uv run ruff check .
uv run ruff format --check .
uv run ty check packages/karu/src tests starter
uv run pytest
```

## Documentation

- **Bundled guides:** `packages/karu/src/karu/docs/` (start at [`documentation.md`](packages/karu/src/karu/docs/documentation.md)), also accessible programmatically via `karu.docs`.
- **Starter agent skills:** `starter/.agents/skills/` (mirrored into `packages/karu/src/karu/_starter_template/.agents/skills/` and copied by `karu new`).
- **Changelog:** [`CHANGELOG.md`](CHANGELOG.md).
- **Principles:** [`docs/principles.md`](docs/principles.md) covers the design principles, the app structure, and where Karu differs from its inspiration.
- **Architecture & roadmap:** [`docs/implementation-plan.md`](docs/implementation-plan.md) covers the reference baseline, hybrid ecosystem boundaries, security invariants, dialect capability matrix, subsystem mapping, and tiered roadmap.

## Status

**Experimental — `v0.2.0`** — Full-stack core spine, pure ASGI 3.0 HTTP/WebSocket kernel with `/up` liveness and `/ready` readiness probes, `openapi` 3.1 generation (automatic AST introspection of in-body `r.validate()`/`r.validate_query()` and middleware, `openapi:export`, Swagger/Scalar UI), per-`App` Prometheus `metrics` (`/metrics`), `tracing` (`RecordingTracer`, per-`App` `OTelTracer`, W3C `traceparent` propagation, `TRACING_SAMPLE_RATIO`/`TRACING_HEADERS`), SQLAlchemy Core DB (`sqlite`/`postgres`, replicas, sticky writes, `where_full_text()`, `order_by_vector_distance()`), migrations with concurrency lock, stateless `@model.dataclass` ORM, Pydantic v2 validation + Precognition, auth/sessions/cache/rate limiting, Jinja2 + Vite + Inertia v3 (+ SSR + `karu.inertia.live()`/`broadcast_live()` + `useLiveProps.ts`), events/queues (including `SQSDriver`)/durable `karu.workflow` (`step` retries/timeout/`fatal`, `parallel`, typed `Inbox`, HMAC `claim_token`, `runs()`, `workflow:*` CLI)/scheduler/tasks, storage/httpclient/process/mail (including `SESTransport`), `karu.sms` (`Twilio`/`Vonage`/`Telnyx`, E.164 `normalize()`, fluent `.to()`/`.use()`), `karu.slack` (`VerifySlackSignature`, OAuth `authorize_url()`/`install()`, `SlackInteractionRouter`), `karu.notification`, `karu.feature` scoped feature flags (`RequireFeature`, `feature:purge`), `karu.search` (`Null`/`Memory`/`Database`/`PgVector`/`Meilisearch`/`Typesense`/`Turbopuffer`, model auto-sync, `search:*` CLI), `karu.reverb` (`ChannelHub`, `reverb:start`) + `karu.broadcast`, `make:*` generators (`model`, `migration`, `handler`, `test`, `listener`, `command`, `seeder`, `job`, `notification`, `workflow`, `mail`, `policy`), `docs:search` (`karu.docs.search_docs()`), full `.env`/`Config` wiring, 13 test fakes + full `karu.testing.contracts` suites + Playwright browser E2E (`tests/e2e/`), bundled `karu.docs`, and starter `.agents/skills/`.

## License

MIT — see [`LICENSE`](LICENSE).
