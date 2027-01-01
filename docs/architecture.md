# Karu — Scope & Architecture

This document records **Karu's** scope, hybrid Python stack, context/lifetime model, security invariants, and database dialect capabilities. For design philosophy and Core vs. Contrib boundaries, see [`docs/principles.md`](principles.md). For the current user-facing API, see [`packages/karu/src/karu/docs/documentation.md`](../packages/karu/src/karu/docs/documentation.md).

---

## Scope

Karu is a learning experiment that carries over its reference framework's design, not every feature. A feature belongs in `karu` core when it is a foundational framework primitive or extension hook and runs without outside help.

**The rule:** everything in Karu works locally on one machine with Python and SQLite or PostgreSQL, and scales cleanly across multiple nodes with PostgreSQL, Redis, and S3-compatible object storage. No core feature requires a proprietary SaaS account (`karu[ai]` is the one exception: it needs a model, from a provider or running locally). Python packages are welcome when they pass the [checks in the principles](principles.md#own-code-or-a-package).

| Status | What |
| --- | --- |
| **In scope (`karu` core)** | The app spine (`App`, `Options`, `Package`, `Registrar`, `UnitScope`), HTTP/ASGI/WebSockets, routing, middleware (Karu and pure-ASGI/Starlette), database/SQLAlchemy ORM/migrations (with PostgreSQL read replicas & advisory locks), validation, auth, sessions, cache & distributed locks, storage (local & S3-compatible via `obstore`), views and Inertia, events, queues, scheduling (`on_one_server` / `without_overlapping`), durable workflows, broadcasting & `reverb` (local and multi-node Redis pub/sub, presence, stream resume), feature flags, runtime settings, ORM audit trail, localization, installable apps (PWA), notifications (mail, database, broadcast), database/pgvector search, mail, metrics/tracing, `karu.verify`, and `karu.testing` fakes/contracts (including `two_apps` multi-node contracts) |
| **In scope, optional core extra** | AI agents on Pydantic AI (`karu[ai]`): model configuration, embeddings, hybrid RAG, saved conversations, streaming chat, durable workflow tool approvals, per-scope token budgets, safe storage attachments, and `AIFake` |
| **Feature- / domain-specific (`karu-contrib`)** | Official opt-in `Package` modules built strictly on `karu`'s public API live in [`antosubash/karu-contrib`](https://github.com/antosubash/karu-contrib) (`admin`, `content`, `ml`, `monitor`, `pages`, `teams`) |
| **First-class scaling & ops extras** | PostgreSQL (`karu[postgres]`), Redis (`karu[redis]`), S3-compatible storage (`karu[storage]`), SMTP (`karu[mail]`), social login (`karu[social]`), OpenTelemetry export (`karu[otel]`). Off by default for zero-setup local dev, first-class and actively maintained for multi-node production |
| **Out of scope** | Hosted proprietary SaaS integrations (SMS, Slack, Amazon SQS, Amazon SES, Resend, Meilisearch, Typesense, Turbopuffer, MySQL, Echo client compatibility). Apps can still add their own through the `Transport`, queue `Driver`, `SearchEngine`, and `NotificationChannel` protocols |

---

## Hybrid Architecture ("Karu Spine + Best-in-Class Python Engines")

Karu owns the spine that holds an application together (`App`, `Options`, `Package`, `Registrar`, `UnitScope`, fail-fast startup validation, pure ASGI `Kernel`, `Router`, and test fakes/contracts) and builds on established Python packages as fully as possible for everything else:

| Layer | Choice | Boundary / Rules |
| --- | --- | --- |
| **Runtime & HTTP** | Pure ASGI 3.0 `Kernel` (with full `lifespan` and `asgi_middleware`), custom `Router`, SSE, `/storage`, served by `uvicorn[standard]` (`proxy_headers=False`) or `granian` | Use Starlette's primitives (`Headers`, `MutableHeaders`, `QueryParams`, `FormData`, `URL`, `UploadFile`, `FormParser`, `MultiPartParser`, `FileResponse`, `WebSocket`, `cookie_parser`) and pure-ASGI middleware (`GZipMiddleware`, `HTTPSRedirectMiddleware`, etc.) directly whenever they satisfy Karu's invariants; keep thin Karu middleware (`HandleCORS`, `TrustHosts`, `web/static.py`) only where Karu enforces stricter security or boot-time checks. **Never** use `BaseHTTPMiddleware` (breaks streaming and `ContextVar` isolation). |
| **Context & lifetime** | Zero global singletons; one `ContextVar` `UnitScope` (`__slots__`) per unit of work, separate `_tx_scope` `ContextVar` (per-tx lock / fail-fast on concurrent query), copy-on-write `_log_attrs` tuple, `BackgroundUnit` (drops live ASGI `Request` & `_tx_scope`) | Never call `structlog.configure()`, `structlog.contextvars.*`, `dotenv.load_dotenv()`, or `trace.set_tracer_provider()`. Every `App` is isolated so tests run in parallel. |
| **Database & ORM** | SQLAlchemy Core + SQLAlchemy ORM (`db.session()`) + local Alembic `Operations(MigrationContext.configure(sync_conn))` inside `run_sync` | Never use global `alembic.op`, raw `AsyncSession`, or `sessionmaker`. Auto-retry once on connection acquisition and safe reads outside transactions; never silently replay ambiguous writes unless marked idempotent. |
| **Validation & JSON** | Pydantic v2 (`pydantic-core`, Rust) beneath a thin Karu facade (`SecretStr`, fail-closed `Encrypted[T]`, `html_safe_json_dumps()`, Pydantic's `MISSING` for omitted keys) | Two-phase validation (authz -> sync `pydantic-core` -> async DB `Unique`/`Exists` only on passing fields/containers). |
| **Views, HTTP, Crypto, Logs, Storage, CLI** | Sync Jinja2 (`enable_async=False`), `httpx2`, `cryptography`, bounded-pool `argon2-cffi`, per-`App` `structlog.wrap_logger()`, `obstore` (optional), `click`, `rich` | Optional third-party drivers live behind `karu[<extra>]` and are never imported eagerly at `import karu`. |

---

## Security Architecture Invariants

Every subsystem must uphold these invariants (enforced via Ruff `"S"`, unit/integration tests, and code review):

- **No silent secret leaks:** `Encrypted[T]` refuses JSON encoding (`TypeError`) and redacts `__repr__`/`__str__`. `orm.HIDDEN` omits sensitive columns (`User.password`, `remember_token_hash`). Config secrets use `SecretStr`. Default `structlog` processor scrubs secret keys and wrapper types.
- **No XSS in embedded JSON:** All `<script>`-embedded JSON (Inertia `<script data-page>`, JSON-LD, inline bootstrap data) uses `html_safe_json_dumps()` escaping `<`, `>`, `&`, `\u2028`, `\u2029`.
- **Fail-closed authorization:** Policies must return an explicit `Decision | bool`; returning `None` raises `TypeError`. `Ability[U]` and `GuestAbility[U]` carry runtime `user_type` + `allow_guest`.
- **Bounded password hashing:** `argon2-cffi` executes on a dedicated bounded `ThreadPoolExecutor` (`HASH_MAX_CONCURRENCY`), never on the event loop or unbounded `asyncio.to_thread()`. Passwords are capped at 1024 bytes; `attempt_throttled()` checks and increments the throttle key before calling `attempt()`, which runs constant-time dummy verification when a user is not found.
- **Domain-separated modern crypto:** HKDF-SHA256 derives subkeys (`"crypt"`, `"cookie"`, `"signed-url"`) from `[APP_KEY, *APP_PREVIOUS_KEYS]`. AES-256-GCM cookies bind cookie name as AAD (`b"karu:cookie:" + name`). Zero SHA-1 in cookies or email verification.
- **Safe CORS, proxies, redirects, and signatures:** `HandleCORS.validate()` fails fast at boot if `allow_credentials=True` with `"*"` or empty origins. `serve` passes `proxy_headers=False` to Uvicorn. `redirect_intended()` and `web.back()` share strict `is_safe_redirect()`. `urls.verify()` checks raw ASGI `raw_path`/`query_string` bytes and rejects duplicate `signature`/`expires`. Cookie session size limit (`4096` B) checks the final encrypted `Set-Cookie` header.
- **Storage, serialization, and runtime hardening:** Local disk operations are symlink-safe (`dir_fd` + `O_NOFOLLOW`), and `/storage` sets `CSP: sandbox; default-src 'none'` + `X-Content-Type-Options: nosniff`. Queue, workflow, session, and cache serialization is strictly JSON-only with startup allowlists (zero `pickle` or dynamic imports). Login throttle keys and DB `remember_token_hash` values are SHA-256 hashed. OAuth2 `pendingLogin` binds `client_id` + `nonce` + TTL with `follow_redirects=False` and HTTPS enforcement. `public/hot` and `INERTIA_DEVTOOLS_*` are gated strictly to `APP_ENV == "local"`. Reverb defaults to `127.0.0.1` + `APP_URL` origin, drops slow consumers via a bounded outbox, fails fast on `workers > 1` without Redis pub/sub scaling, and rejects `:` in `socket_id`/`channel_name`.

---

## Database Dialect Capability Matrix

| Capability | SQLite (`aiosqlite`) | PostgreSQL (`psycopg`) |
| --- | --- | --- |
| Transactional DDL | Emulated (`isolation_level = None` + `BEGIN` listeners) | Native |
| Table rebuild (`alter`) | Alembic `batch_alter_table` + `PRAGMA defer_foreign_keys = ON` | Native `ALTER TABLE` |
| WAL / concurrency | Auto WAL + `busy_timeout=5000` on file DBs | MVCC |
| Bulk `IN` | `IN (...)` | `= ANY(:ids)` |
| `RETURNING` / claim | Supported (3.35+) | Native `UPDATE ... RETURNING *` |
| Concurrent indexes (`online()`) | Not supported | `CREATE INDEX CONCURRENTLY` (`NoTransaction`) |
| Vector / full-text | FTS5 fallback / limited | `pgvector` + `tsvector` |
| Partial indexes | Supported | Supported (used by DB queue) |
