# Changelog

All notable changes to **Karu** are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **Site-wide password gate (`karu.middleware.SiteLock`):** optional outermost middleware for staging, preview, and pre-launch deployments supporting hashed (`password_hash`) or plaintext (`password`) secrets and live `karu.settings` (`setting_key`), encrypted credential-bound unlock cookies, per-IP rate limiting, same-origin POST validation, safe `next` redirects, Inertia `409`/`X-Inertia-Location` and JSON `403` responses, a self-contained mobile-first branded unlock page, and `TestClient.unlock_site()`.
- **Generic OIDC provider (`karu.auth.social`):** added `OIDCProvider` and `OIDCDiscovery` with per-instance OpenID Connect Discovery 1.0 (`.well-known/openid-configuration`) and JWKS caching, strict issuer/HTTPS validation, ID token signature and claim verification (`iss`, `aud`, `exp`, `nonce`, `at_hash`), optional userinfo enrichment, configurable `claim_map` (including nested dot-paths for `groups`/`roles`), RP-initiated `logout_url()`, and seamless `client.fake_http()` support.
- **Verification URI opt-out (`VerifyConfig.skip_uris`):** exclude specific route URIs or wildcard patterns from live ASGI probe requests in `karu.verify`.
- **Scaffolding (`make:model`, `make:handler`):** added `json` (`orm.Json`) and `encrypted` (`orm.EncryptedText(Encrypted)`) field types to `make:model` and `make:migration`, emitted explicit `orm.Numeric(10, 2)` for `decimal` fields, noted `as_team(team.id)` / `team_id=...` in `make:model --team -f` factory docstrings, and added `--auth` to `make:handler` to wrap generated Jinja/React pages in `layouts/app.html` or `AppShell`.
- **API ergonomics (`karu.storage`, `karu.web`, `karu.config`, `karu.queue`):** `disk_file()` and `disk_download()` now accept configured disk names (`Disk | str`) in addition to `Disk` instances; `Response(headers=...)` now accepts plain `Mapping[str, str] | MutableHeaders | None` while keeping `Response.headers` typed as `MutableHeaders`; `Env` adds non-underscored `int()`, `float()`, `bool()`, and `list()` aliases alongside `int_()`/`float_()`/`bool_()`/`list_()`; and `karu.queue` exports typed `JobMeta` and `job_meta()` to inspect `@job(...)` metadata cleanly under static type checkers.
- **Add-on docs discovery & reading (`karu.docs`, `docs:read`):** `list_docs()`, `read_doc()`, and `search_docs()` / `karu docs:search` now discover bundled `*.md` guides from installed add-on packages via `karu.docs` entry points (indexed as `<entry-point>/<filename>.md`), while preserving the `ADDON_PACKAGES` `README.md` fallback; added standalone `docs:read <doc> [--section <query>]` (and `karu.docs.extract_doc_sections()`) to read core or add-on guides from the CLI even when app boot fails.
- **Storage, Web & Social ergonomics (`karu.storage`, `karu.web`, `karu.auth.social`):** added scope-aware `karu.storage.disk(name=None)` facade; re-exported `UploadFile` from `karu.web`; added typed `@overload` `SocialManager.driver(name, provider_type)` with runtime `isinstance` validation; and allowed 2-arg `Callable[[Config, Env], Mapping[str, Any]]` factories on `Options.social_providers`.
- **Workflow cancellation reason (`karu.workflow`):** `workflow.cancel(run_id, reason=...)`, `WorkflowManager.cancel(run_id, reason=...)`, and `WorkflowFake` now accept an optional `reason: str | None = None` persisted on `WorkflowRun.error` and forwarded to `RunCancelled.reason` (with `WorkflowFake.assert_cancelled(run_id, reason=...)`).
- **Testing & contract ergonomics (`karu.testing`):** `contract_app_structure` now allows `app/settings.py` as a standard top-level module, and `HttpFake.response(body=..., status=...)` now accepts `status` positionally (as well as `body=None`).

### Changed

- **i18n extraction (`i18n:extract`, `i18n:check`):** `i18n:extract` now only extracts application catalogs (`messages.po` and `frontend.po`) by default; pass `--with-framework` to generate or update `karu.po` with Karu's built-in framework strings, and `--with-packages` to include untranslated strings from installed packages in `messages.po` (`i18n:check` reports untranslated package strings as an informational note unless present in `messages.po`).
- **Bundled guides & agent skills:** updated `cli-and-reference.md`, `integrations-and-io.md`, `validation-and-security.md`, `workflows.md`, and the `testing-karu-apps`, `views-and-localization`, and `realtime-and-broadcasting` skills with `karu-contrib[ml]`/`[sharing]`/`[analytics]` references, admin `Resource` slug rules, `HttpResponse` bool properties, `DatabaseSearchEngine` config, `InTeam()` 404 anti-enumeration, RFC 6750 `invalid_token` header, `SecretStr` vs `Encrypted[T]`, `WorkflowRun` decoded `result`, all 15 `TestClient` fakes and helper signatures, `page_head` context key guidance, and Reverb subscription protocol events.
- **Bundled guides & agent skills (ergonomics polish):** updated `http-and-routing.md` (`SiteLock` via `Services.build(env)` with `403`/`422` notes and `ValidateSignature` import cross-reference), `validation-and-security.md` (`Encrypted[T]` in Pydantic models), `testing.md` (`HttpFake.recorded()`), `deployment-and-observability.md` (labeled `metrics.counter(..., label_names=...)` example), `async-and-operations.md` (`request.app.cache.remember(...)` one-liner), and the `testing-karu-apps`, `ai-agents`, `queues-and-integrations`, and `building-modules` skills.

### Fixed

- **Verification SSE probes (`karu.verify`):** GET probes now use bounded streaming (`client.stream()`) so open `text/event-stream` (`event_stream`) routes are verified and closed cleanly without hanging to EOF, and timed-out probes report a `probe-timeout` finding.
- **Standalone CLI commands (`karu.run`):** `docs:read`, `docs:search`, `key:generate`, `new`, `agents:update`, and `--version` invoked via `python main.py` now execute without booting `App`, so they remain usable even when the application has a startup error.
- **Reverb WebSocket testing (`karu.reverb`):** `resolve_session_user()` now falls back to `ACT_AS_USER_SCOPE_KEY` so `TestClient.websocket()` honors `client.acting_as(user)` in channel authorizers even when `Options(users=...)` is not configured.
- **Testing (`TestClient.inertia()`, `TestResponse.diagnostics()`):** state-changing Inertia requests (`POST`, `PUT`, `PATCH`, `DELETE`) now automatically mirror the `XSRF-TOKEN` cookie (URL-decoded) into `X-XSRF-TOKEN` unless an `X-XSRF-TOKEN` header is explicitly provided or `csrf=False` is passed; `TestResponse.diagnostics()` now strips `<style>`/`<script>` tags and extracts readable plain-text error details from HTML 4xx/5xx responses instead of truncating inside `<head><style>`.
- **Boot diagnostics (`karu.StartupError`):** nested `StartupError` instances raised during `App` boot (e.g., from `register()`, `configure()`, packages, or `Services.build()`) are now flattened into the outer `StartupError.errors` tuple instead of double-wrapping.
- **Cryptography (`karu.crypt.Encrypted[T]`):** added Pydantic v2 core and JSON schema hooks so `Encrypted[T]` works directly inside `BaseModel` schemas without `arbitrary_types_allowed=True`, validates inner values, stays fail-closed on JSON serialization, and emits `format: "password"` and `writeOnly: true` in JSON Schema / OpenAPI.
- **Database (`db.session()`):** calling `await session.commit()` followed by further operations (such as `await session.refresh()`) inside `async with db.session()` now raises a `DBError` advising `await session.flush()` instead of `await session.commit()`.
- **Scaffolding (`make:model`, `make:seeder`, `karu new`):** sorted `app.models.*` imports alphabetically alongside `Base` (avoiding Ruff `I001` for foreign keys sorting before `base`), clarified the `make:model` error message when a field name is reserved by SQLAlchemy `DeclarativeBase` (such as `metadata` or `registry`), wrapped the `make:seeder` module docstring to avoid `E501` for long seeder names, and normalized `[tool.uv.sources]` paths in `karu new` so `karu` and sibling `karu-contrib` use the same relative/absolute format.

## [0.0.13] - 2027-01-01

### Added

- **Lifecycle events (`karu.queue`, `karu.workflow`, `karu.ai`):** added optional `duration_ms: float | None = None` to `JobProcessed`, `JobFailed`, `RunCompleted`, `RunFailed`, and `RunCancelled`, and exported `karu.ai.AIUsageRecorded` eagerly without requiring the `karu[ai]` extra so apps and contrib packages can listen to AI usage events unconditionally.
- **Pure-ASGI middleware (`Options.asgi_middleware`, `Registrar.asgi_middleware()`):** mount standard pure-ASGI middleware (such as Starlette's `GZipMiddleware`, `HTTPSRedirectMiddleware`, or custom ASGI 3.0 middleware) directly on `App` with fail-fast boot validation (rejecting `BaseHTTPMiddleware` subclasses and invalid arguments) while preserving ASGI lifespan.
- **Multi-node cluster mode (`APP_CLUSTER`):** fail-fast boot validation (`multi_node_problems()`) catching process-local and host-local drivers (`memory`/`file` cache or sessions, `memory` queues/features/settings, `local` broadcast, and SQLite `DB_URL`) in `APP_CLUSTER=true` or deployed multi-worker (`SERVER_WORKERS > 1`) environments, plus `cluster.local_storage` warnings and `has_local_locks(..., cluster=True)`.
- **Cross-node `SettingsManager` invalidation:** when a shared cache is active, `settings.set()` and `settings.reset()` bump a shared version key so other nodes invalidate their TTL snapshot immediately.
- **Database read-replica resilience:** automatic unhealthy-replica cooldown (`replica_cooldown=30.0`) and fallback to `primary_engine` on `ConnectionLostError` / `is_database_away()`.
- **Multi-node contract tests (`karu.testing.contracts`):** added `contract_cross_node_sessions`, `contract_cross_node_settings`, `contract_cross_node_schedule`, and `contract_cross_node_queue`.

### Changed

- **Principles & architecture:** updated `docs/principles.md`, `docs/architecture.md`, `AGENTS.md`, and scaffold lint rules to encourage reusing installed packages (including Starlette's pure-ASGI middleware, keeping only `BaseHTTPMiddleware` banned) and to treat multi-node scaling (PostgreSQL, Redis, S3-compatible storage) as a first-class capability.
- **Error pages:** the page for an error, the offline page and the page of a workflow's link have the design of the login pages: a panel with the app's name and kolam, and the text with its buttons on a sheet below it, or beside it from a tablet on. The code of the error is below the buttons, as "Error 404". `Error.tsx` of a new app looks the same. A Content-Security-Policy that names `BUILT_IN_STYLE_SOURCE` needs no change; one with the hash written out needs the new one.
- **Mails:** `branded_html()` and `notice_html()`, which Karu's own mails use, have the name of the brand on a band at the top of the card, in a dark shade of the accent. Corners are rounder and the heading is larger.

## [0.0.12] - 2027-01-01

### Changed

- **Contrib packages extracted to `karu-contrib`:** moved `karu-admin`, `karu-content`, `karu-ml`, `karu-monitor`, `karu-pages`, and `karu-teams` out of this repository into [`antosubash/karu-contrib`](https://github.com/antosubash/karu-contrib) (a single `karu-contrib` distribution with per-module extras `karu-contrib[admin]`, `karu-contrib[content]`, `karu-contrib[ml]`, `karu-contrib[monitor]`, `karu-contrib[pages]`, `karu-contrib[teams]` under the `karu_contrib.*` namespace). Updated `karu new --admin` / `--teams`, `starter`, `contract_package()`, and the release workflow to publish only `karu`.

### Added

- **Brand (`karu.brand`):** a foundation for the look of every page. `/_karu/theme.css` has `--karu-accent-deep`, a dark shade of the app's accent for large areas, `--karu-on-accent-deep` for the text on it, and `--karu-kolam`, a drawing of loops around dots that Karu chooses from the app's name. `kolam_svg(name)` returns the drawing, and `/_karu/kolam.svg` serves it. See the guide `theming.md`.
- **Docs:** the new guide `custom-theme.md` shows step by step how to replace the look of Karu with your own, and `docs/design.md` has the numbered rules for the pages that Karu ships. The theme goes in `app/theme.py`, which `contract_app_structure` now allows.
- **Mobile-first UI verification (`karu.verify`):** `python main.py verify --browser` now enforces mobile-first UI invariants as errors — failing on missing responsive `<meta name="viewport" content="...width=device-width...">` metadata or horizontal overflow at the `390×844` mobile viewport, and capturing console, page, network, and broken-image errors during the mobile viewport pass as well as desktop.
- **ML serving spine (`karu-ml`):** new first-party workspace package (zero third-party ML dependencies) providing `MLPackage`, `ModelRegistry` (`background`/`eager`/`lazy` load modes, process-role scoping via `app.serving` / `KARU_ML_GROUPS`, `/ready` integration, and reference-counted `ModelLease` draining), bounded `InferencePool` (`ThreadPoolExecutor` with unified admission backpressure returning HTTP `503` `ModelOverloadedError` and non-blocking shutdown), hardened `MicroBatcher` (pre-dispatch cancel eviction, post-dispatch shielding, per-item error isolation, and OTel Span Links without leaking `UnitScope`), TOCTOU-free `0o600` SHA-256 `stage_artifact()` / `verify_onnx_external_data_paths()`, and `karu_ml.testing.fake_ml()`.
- **Core package & testing hooks (`karu`, `karu.testing`):** added `Registrar.readiness_check(name, fn)` for packages and apps to contribute named sync/async checks to `/ready` (executed inside an app `UnitScope` with timeout and scrubbed error handling), and promoted `Fake`, `InstalledFake`, and `track` to public exports of `karu.testing`.
- **AI token budgets & safe storage attachments (`karu.ai`):** added `ai.TokenBudget` capability (per-scope fixed-window atomic pre-reservation, shielded reconciliation on error/cancellation, `TokenBudgetExceededError` HTTP `429`, and `AIUsageRecorded` events) and `ai.storage_attachment()` (disk allowlist, path normalization, `owner_check`, pre-read + streaming byte caps, magic-byte media-type sniffing blocking HTML/SVG by default, and textual character caps).
- **Durable AI workflows (`karu.ai`, `karu.workflow`):** added `ai.run_in_workflow()`, `WorkflowAgentResult`, `WorkflowApprovalRequest`, `approval_signal_name()`, and `approve_tool_payload()` to run unwrapped Pydantic AI agents across replayable `karu.workflow` turns with sequential tool execution, base64 `ModelMessage` history serialization, and fail-closed scoped human-in-the-loop tool approvals (`ctx.wait_for_signal()` / `ctx.resume_url()`).
- **Hybrid & batch vector search (`karu.search`, `karu.ai`):** added `BatchEmbedder` (`embed_documents=`) and `dimensions=` validation to `PgVectorSearchEngine` (plus `ai.batch_embedder()`), optional `index="hnsw" | "ivfflat"` and `metric=` support on `pgvector_documents_migration()` / `create_pgvector_documents_table()`, and pre-filtered Reciprocal Rank Fusion (`SearchQuery(mode="hybrid", rrf_k=60)` / `.hybrid()`) on `PgVectorSearchEngine` and `MemorySearchEngine`.
- **AI embeddings (`karu.ai`):** scope-backed `ai.embed_documents()`, `ai.embed_query()`, and `ai.embedder()` helpers over Pydantic AI's `Embedder`, configured via `Options(ai_embedding_model=...)` or the `"ai.embedding_model"` runtime setting (with boot-time provider validation, `ai.timeout`, and per-`App` tracing), plus fail-closed deterministic fake embeddings and `assert_embedded()` / `assert_not_embedded()` / `assert_nothing_embedded()` assertions on `AIFake` (`client.fake_ai()`).
- **Monitor (`karu-monitor`):** a new optional first-party package (`MonitorPackage`) for in-app activity inspection and production health monitoring. Captures correlated HTTP requests, SQL queries (with slow query and N+1 duplicate-query detection), grouped exceptions with scrubbed stack traces, queued jobs, scheduled tasks, workflows, auth events, WARNING+ logs, opt-in ORM model mutations, outbound HTTP requests, sent mail metadata, cache events, console commands, and broadcasts — plus time-bucketed production aggregates (`1h`, `6h`, `24h`, `7d`) with inline SVG throughput/error charts and slowest-route, slowest-query, top-exception, and active-user leaderboards even when `monitor.sample_rate` is `0.0`. Includes a server-rendered UI at `/monitor` (fail-closed outside `APP_ENV=local` unless `can_view` is configured), live runtime settings on `karu.settings` at `/monitor/settings`, cursor-based SSE streaming at `/monitor/stream`, optional `karu-admin` integration (`karu_monitor.admin.monitor_admin_pages()`), test assertion helpers (`karu_monitor.testing`), hourly scheduled pruning, and CLI commands (`monitor:prune`, `monitor:clear`, `monitor:pause`, `monitor:resume`).
- **Core lifecycle events:** added zero-overhead events dispatched only when listeners are attached: `karu.httpclient.HttpRequestFinished`, `karu.mail.MailSent` (metadata-only), `karu.cache.CacheEvent`, `karu.console.CommandFinished`, and `karu.broadcast.BroadcastDispatched`.
- **ORM Audit Trail (`karu.audit`, `orm.Auditable`, `karu-admin`):** optional per-`App` field-level audit logging (`Options(audit=True | AuditConfig(...))`, `Options(audit_store=...)`, `DatabaseAuditStore`, `MemoryAuditStore`, `audit_migration()`) using two-phase SQLAlchemy session capture (`before_flush` + `after_flush_postexec`) inside the same transaction for `create`, `update`, `soft_delete`, `restore`, and `delete` actions with `user_id`, `request_id`, and `karu.dates.now()` timestamps, automatic redaction of `orm.HIDDEN`, `EncryptedText`, `SecretStr`, `__audit_redact__`, and `log_secret_keys`, per-model `__audit__` / `__audit_exclude__` / `__audit_type__` options, ContextVar `karu.audit.paused()`, `AuditFake` (`client.fake_audit()`), `contract_audit_store`, and an operator `/admin/audit` log browser in `karu-admin`.
- **Storage:** custom storage driver factories via `Options(storage_drivers=...)`, `Registrar.storage_driver(name, factory)`, `StorageManager.register_driver()`, `StorageManager.build(driver, **settings)`, and declarative `CustomDisk(driver, settings, public=False)` (lazily instantiated on first access, validated at startup, and skipped when faked in tests).
- **Queues:** `QUEUE_CACHE_STORE` (`QueueConfig.cache_store`) to route queue unique locks, debounce state, and cache-backed queue metadata to a named cache store (validated at startup) without changing the default cache store.
- **CSRF (`ValidateCSRFToken`):** added `origin_only=True` and `allow_same_site=True` options so stateless routes can validate `Sec-Fetch-Site` (with single-`Origin` header fallback when Fetch Metadata is omitted) without requiring `StartSession` or setting cookies.
- **HTTP / Proxies:** `TRUSTED_HEADERS` (`ServerConfig.trusted_headers`) and `Proxies.with_headers(*headers)` to restrict which `X-Forwarded-*` / `Forwarded` headers are trusted (stripping unlisted forwarded headers before reading and failing fast on unknown header names at startup).
- **Vite:** `ASSET_URL` (`AppConfig.asset_url`, `Vite(..., asset_url=...)`) to prefix built Vite scripts, stylesheets, and module preloads with a CDN base URL while keeping local HMR dev server precedence.
- **API Tokens:** `RequireTokenScopes` now includes the RFC 6750 `scope="..."` parameter on `401 Unauthorized` `WWW-Authenticate` challenges (in addition to `403 insufficient_scope`).
- **Authentication:** TOTP two-factor authentication (`TwoFactorAuthenticatable`, `TwoFactorUpdater`, `TwoFactorCredentials`, `TwoFactorSetup`, `TwoFactorRequiredError`, `enable_two_factor()`, `pending_two_factor_setup()`, `confirm_two_factor()`, `challenged_user()`, `complete_two_factor_challenge()`, `verify_two_factor()`, `regenerate_recovery_codes()`, `disable_two_factor()`, inline SVG QR code rendering, single-use recovery codes, atomic compare-and-swap persistence in `ModelUsers`, and `TestResponse.two_factor_code()`), plus password confirmation (`RequirePassword`, `confirm_password()`, `password_confirmed_recently()`, and `TestClient.password_confirmed()`).
- **Database:** `DB_POOL_SIZE` (minimum `1`, default `10`) and `DB_MAX_OVERFLOW` (minimum `0`, default `20`) environment variables to configure SQLAlchemy's connection pool in deployment without custom `Options(config=...)` wiring.
- **Queues:** top-level `karu.queue.dispatch()` and `karu.queue.dispatch_sync()` helpers for the current application scope, matching `karu.event.dispatch()` and `karu.workflow.start()`.
- **Runtime settings:** `karu.settings.get()`, `set()`, `reset()`, `SettingsManager`, and `SettingsFake` now accept `Setting[T]` objects in addition to string keys, preserving the setting's value type for static type checkers.
- **Framework verification (`karu.verify`):** built-in `python main.py verify` command (`--manifest`, `--browser`, `--report`, `--no-report`, `--json`, `--no-structure`, `--strict`) and `verify_app()` / `assert_verified()` helpers that run fresh migrations, `contract_app_structure`, static `route(...)` reference checks, CSRF/auth/verified-email/guest-only guard probes, internal link/asset crawling across guest and authenticated actors, bad-parameter / empty-payload boundary checks, optional Playwright browser checks (console/JS/network errors, broken images, horizontal overflow, desktop/mobile screenshots) with self-contained HTML reports, `Options(verify=VerifyConfig(...))` opt-outs, and `VerifyScenario` hooks (both app-level and via `Registrar.verify_scenarios(...)`).

### Changed

- **New apps (`karu new`):** the welcome, login, sign-up and password pages have a new look for phones, tablets and desktops, built on `docs/design.md`: the kolam of the app on top on a phone, and next to the form from 640px. Passwords have a button that shows them, errors have an icon, and an app without a logo gets a small kolam in place of its first letter. Existing apps keep their pages. In a React app `AuthPage` takes `heading` and `intro`, and `TextField` takes `hint`. With `--jinja`, `layouts/base.html` has the blocks `look`, `styles` and `intro`.
- **New apps (`karu new --auth`):** the home page greets the user, and the pages for users have a navigation that is a bar at the bottom of a phone, a rail of icons on a tablet and a sidebar on a desktop. The pages of `karu-teams` keep their own menu for now. Add your links in `components/AppShell.tsx`, which replaces `AppHeader.tsx`, or in `layouts/app.html` with `--jinja`. With one link only, a phone shows no bar. The route stays `/dashboard`.
- **Database:** raised default `DatabaseConfig.pool_size` from `5` to `10` and `max_overflow` from `10` to `20`, and stopped internal `SELECT`-only ORM lookups (`find_by`, `find_by_key`, `read_in_batches`) from toggling `SET default_transaction_read_only` on shared primary PostgreSQL pools.
- **Authentication:** `ApiTokens.authenticate()` now resolves standard single-table `ModelUsers` tokens and users in a single SQLAlchemy Core `LEFT JOIN` query instead of two pool checkouts and an ORM `AsyncSession`.
- **OpenAPI:** `/openapi.json` now defaults `servers` to `APP_URL` when `OpenAPIConfig.servers` is omitted, so generated Scalar/Swagger examples include a runnable host URL; `karu new --api` also annotates its scaffolded `/api/ping` and `/api/current-token` handlers with `@openapi(response=...)`.
- **Sessions & Cookies:** `Cookie.to_header_value()` now formats unquoted RFC-legal cookie values directly instead of building an `http.cookies.SimpleCookie` on every call (falling back to `SimpleCookie` for quoted values), `CookieSessionStore.encode_cookie()` encrypts JSON bytes into a single `Cookie` with precomputed AAD, and `StartSession` caches immutable `_CookieSettings`.

### Fixed

- **Strings (`uuid7`, `ulid`):** `uuid7()` and `ulid()` now increment monotonically within the same millisecond (protected by a thread lock), preserving creation order when multiple rows are inserted in the same millisecond.
- **Database:** `DBError` instances produced by `translate_db_error()` now record `callsite` pointing to the first application stack frame outside Karu/SQLAlchemy DB internals.
- **Workflows:** the `QUEUE_DRIVER=sync` warning now logs via `app.logger` when the app starts serving rather than during `App()` construction, so CLI commands like `docs:search`, `make:*`, and `openapi:export` no longer print it to output.
- **Content:** Content Studio now composes collection and status filter pills, adds a *Back to site* header link, shows `—` for draft newsletter issues in the *Delivered* column, left-aligns Markdown tables, keeps draft-recovery buttons grouped, widens the backup note input so its placeholder isn't truncated, avoids leaking a stale *Saved.* banner after *Preview*, flashes *Published.* / *Unpublished.* for publish toggles, highlights invalid fields with a danger border, and widens the Studio header container so desktop nav and actions fit on one row at `1280px`.
- **Page builder:** fixed mobile horizontal overflow in the `/builder` topbar and `/builder/import` action buttons, kept desktop topbar actions aligned on the top row, centered empty-state buttons and aligned header button order on `/builder/chrome`, added a *Back to editor* link to the draft preview banner, reduced the editor toolbar title flex-basis so desktop actions stay on one row at `1280px`, wrapped the mobile Components sheet heading and *Close* button in a flex row (resetting scroll position on open), and hid the mobile sub-nav scrollbar track.
- **Admin:** format `id` column labels as `ID` instead of `Id`, show a `Choose…` placeholder option on empty `<select>` fields, align the read-only tenant owner summary with the edit form width, add a *Back to site* link and code-block formatting on the `/admin/setup` onboarding page, link the password length hint via `aria-describedby`, style destructive `a.danger` links in the danger color, keep the mobile search input and submit button on one row, emit an inline fallback favicon when PWA is not configured, style the in-memory runtime settings and feature flags notes as informational notices with visible *Reset* / *Change* column headers, and use a flex-column body layout with tighter auth/setup card margins to eliminate vertical clipping and 5px overflow.
- **New apps:** scaffolded React, Jinja2, and `--api` apps now set `cfg.app.name` to the app's name via `Options(configure=...)` so OpenAPI docs, Admin, Teams, and Content Studio show the app's name instead of `Karu`; fixed the stale `configure_middleware` comment in `--api` apps.
- **OpenAPI:** Swagger UI (`/docs`) and Scalar (`/scalar`) pages now include an inline data-URI favicon to prevent `/favicon.ico` 404 console errors, and `docs/http-and-routing.md` no longer lists removed `OPENAPI_*` environment variables.
- **Security:** `allowed_ws_origins()` now only includes `CORS_ALLOWED_ORIGINS` when `CORSConfig.allow_credentials=True`; WebSocket origin checks and `HandleCORS` reject duplicate `Origin` headers; `CookieSessionStore.decode_cookie()` fails closed on missing or invalid expiration claims; `OTelTracer.scrubbed_provider()` redacts secrets and exception details on Pydantic AI spans; `Client.public_only()` omits outbound `traceparent` headers; `karu_push` device cookies are HMAC-signed via `karu._internal.signing`; JSON serialization refuses raw `pydantic.SecretStr` alongside `karu.SecretStr`; `karu-teams` self-service pages enforce `X-Frame-Options: DENY` and a strict CSP; `karu-content` signed newsletter pages set `Cache-Control: no-store` and `Referrer-Policy: no-referrer`, re-validate `url` custom fields at render time, and constrain `url.intended` to the studio prefix (matching `karu-pages` editor login and `Referrer-Policy: no-referrer` on signed draft previews); `karu_pages.forms.comes_from_this_site()` compares full `(scheme, netloc)` origins; and the starter app throttles `POST /api/auth/register` and `POST /conversations`.
- **Teams:** capitalized `ID` on the admin team detail page and styled *Delete the team* on team settings as a destructive button (`teams-danger`).

## [0.0.11] - 2026-12-27

### Added

- **Runtime settings (`karu.settings`):** typed, runtime-editable application settings with `MemorySettingsStore` and `DatabaseSettingsStore` (`SETTINGS_STORE=database` + `settings_migration()`), per-`UnitScope` memoization, built-in settings (`app.name`, `app.locale`, `app.timezone`, `mail.from_address`, `mail.from_name`, `ai.model`, `ai.timeout`, `ai.trace_content`), CLI commands (`settings:list`, `settings:set`, `settings:reset`), `SettingsFake` (`client.settings()`), and `contract_settings_store`.
- **Admin:** a *Settings* page (`/admin/settings`) for operators (`can_operate`) to edit and reset runtime settings with typed inputs, secret masking, and audit history.
- **Page builder:** a field of the *Form* block can be a dropdown, with choices that you write separated by commas.

### Changed

- **Configuration:** trimmed environment variable loading from 134 variables down to deployment and boot-time essentials (secrets, URLs, host/port, drivers/stores, deployment toggles, and proxy/worker topology). Static options now live on `Config` / `Options` in Python code, and runtime-changeable values (`app.name`, `app.locale`, `app.timezone`, `mail.from_address`, `mail.from_name`, `ai.model`, `ai.timeout`, `ai.trace_content`) moved to `karu.settings`.
- **New apps:** the React headers of a new app show the brand's logo (`logo`, and `logo_dark` for a dark page), as the `--jinja` layout does.
- **New apps:** building the image of the `Dockerfile` that `karu new` writes no longer prints `debconf` warnings or a notice about a newer npm.

### Fixed

- **Admin:** the Jobs page works while a queue connection is away, and names it. *Run all again* and *Delete all* go on with the other connections.
- **Queues:** a chain goes on when a worker stops just as the answer to the report of a finished job is lost.
- **Content:** `content:sync` writes a slash in a front matter `slug` as a hyphen, so `2026/hello` is at `2026-hello`. Before, the entry had no working address. An entry synced that way gets the new slug at the next sync. That sync writes the entry from its file again.
- **Content:** `content:sync` no longer moves the publication date of a published file without `published_at` to the time of the sync.
- **Content:** `content:sync` lists a file whose path is longer than 500 characters instead of failing on it, and a new file can take the slug that another file gives up in the same run.
- **Search in the studios:** `%` and `_` in the search of the content entries, subscribers and pages lists match themselves instead of any text.
- **Content:** the subscriber CSV export also escapes a formula that follows a space or a line break, and `content:sync` reports two files with the same slug and language instead of letting one overwrite the other.
- **Page builder:** a *Form* block without stored fields, or with an invalid one, accepts the default fields that it shows.
- **Page builder:** what a block shows for a setting that it doesn't store, such as the labels of a *Form* block, is in the language of the page, not in English.
- **Page builder:** a required dropdown of a *Form* block without choices no longer shows the `*`, as nobody can fill it in.

## [0.0.10] - 2026-12-27

### Upgrading from 0.0.9

1. Upgrade Karu and every `karu-*` package together, for example `uv lock --upgrade-package karu --upgrade-package karu-pages` (name each one you use), then `uv sync`.
2. **With `QUEUE_DRIVER=database`,** add a migration that calls `create_queue_tables(schema)` again, with the table names that you used the first time. `uv run karu make:migration faster_queue` writes an empty one. It keeps the jobs and replaces an index. Without it the queue still works, but slows down as jobs wait, and `migrate:check` reports it.
3. Run `migrate`. It also creates `content_redirects` for `karu-content`, which keeps the old addresses of articles that move.
4. Run `uv run karu agents:update` (merge `AGENTS.md.new` if it writes one). If it updates `AGENTS.md`, or finds it up to date, it also writes `.agents/.karu-agents.sha256`: commit that file with the guides. Then run your tests.
5. **If your site has a header made in the page builder,** add links to Articles, News and their feeds to its menu. Article and list pages of `karu-content` show that header in place of their own (since 0.0.9).
6. **On SQLite, existing tables still accept a text that is longer than its column.** `migrate:check` lists such texts. To add the rule, shorten them and declare the column again with `change()` in a migration.
7. **Files that `karu new` wrote are yours and don't change.** An app that shows files from the `public` disk adds `mount_storage_routes(router, "public")` to `app/routes/web.py`, unless it already mounts one at `/storage` (a second mount stops startup).
8. **Server-rendered logout forms of your own** get `data-pwa-logout`, so that they ask before forms that are not sent are deleted.
9. **In a React app,** copy these files of `resources/js/` from a new app to get the same: `lib/focus.ts` with the `keepFocus()` call in `app.tsx`, and `lib/karuPwa.ts`. An app made with `--auth` also copies `components/LogoutButton.tsx`, `components/AccountMenu.tsx`, `components/AppHeader.tsx` and `pages/EmailVerifications/Create.tsx`. For forms that keep their text over an expired session, copy `hooks/useKeptForm.ts` and `components/KeptNotice.tsx` and use them in the form: no form does so by itself. An app made before 0.0.9 also copies `components/DateTime.tsx` (and, with `--auth`, `components/TextField.tsx`) and adds `inertia.share_request("app_timezone", request.app.config.app.timezone)` to `ShareInertiaProps`.
10. **If you don't set `MAIL_FROM_NAME`,** mails are now sent in the name of your brand, or `APP_NAME`, instead of "Karu".
11. **If you translate Karu's texts,** run `i18n:extract` and add the new ones, such as those of the offline notice and the logout question.
12. **If your code or tests expect the old answers:** a text with a NUL character is a `422`, the `409` of a duplicate or broken reference has a new message, and an Inertia write that gets a `409` is redirected back with it.
13. **If you have a queue driver of your own,** `release()` must store the envelope that it gets. A search engine of your own must list every document for an empty query, as the contract tests now check. If you watch queues, `karu_queue_depth` now covers every queue of a connection, and `queue:failed` lists the newest 50.

### Added

- **Queues:** `queue:status`, and `counts()` on the queue manager, show how many jobs wait, are delayed and run in each queue. `queue:work --sleep` sets how long an idle worker pauses.
- **Admin:** the Jobs page shows what waits in each queue, and can run again or delete all failed jobs at once.
- **Content:** preview a draft on its public page before publishing it. `entry_url()` links to an entry from app code, and the new events `EntryUpdated` and `EntryDeleted` say when one changes or goes.
- **Content:** published articles and their lists are in `/pages/sitemap.xml` and link to their other languages. Articles carry Open Graph, Twitter and JSON-LD data, and lists a description and canonical address.
- **Page builder:** a *Language links* block links a page's other published languages, which also name each other with `hreflang`. `extend(r).sitemap()` and `SitemapEntry` add other addresses to the sitemap, and `Prop(translate=False)` keeps a default that is a key, not a text.
- **React apps:** `useKeptForm` keeps a signed-in user's form over an expired session.
- **Installable apps:** a logout asks before it deletes forms that are not sent yet.
- **Teams:** `TeamsPackage(links=..., home_label=...)` adds links to the menu of its pages and names the tab to your home page.
- **Generators:** `make:migration create_queue_tables`, and the other names of Karu's table functions, write the migration that makes those tables. `make:test` writes a sign-in test for a guarded route (`ViaGuard` has `is_optional` and `uses()`).
- **Mail:** `notice_html()` accepts `link_hint`.
- **Docs:** how to refuse an edit of an older version of a record.
- **New apps:** server-rendered apps have styles for tables and groups of fields.

### Changed

- **Database:** on SQLite, a new `string()` column refuses a text that is longer than the column, as on PostgreSQL. Existing tables stay as they are, `migrate:check` lists the texts that are too long, and `change()` adds the rule to a column.
- **Installable apps:** on pages with `pwa_head()` and its notice, Karu's script now asks the server before each posted form, and sends what was in the form at the click. It listens on `window`, so your own listeners on `document` can still cancel a form.
- **Errors:** the `409` for a duplicate value or a broken foreign key says what happened instead of "Conflict".
- **Inertia:** a `409` from a write redirects back with a message instead of showing the error page, and a reload of an open page that gets a `403` or `404` says that access is gone or the page was removed.
- **Queues:** `queue:failed` lists the newest jobs first and at most 50 (`--limit` for more), the `karu_queue_depth` metric covers every queue of a connection, and many jobs dispatched at once on Redis are sent together, which is several times faster. A queue driver of your own must store the envelope that `release()` gets; the driver contract tests check it.
- **Admin:** a failed job's page starts with the error, and the workflow list shows "Started at".
- **Mail:** the default sender's name is the brand's name, or `APP_NAME`, instead of "Karu". `config.mail.from_name` is `None` unless `MAIL_FROM_NAME` is set.
- **New apps:** React and server-rendered apps serve the `public` disk under `/storage`, server-rendered pages are titled with the brand, `make:handler` pages set their own title, and after a validation error on a server-rendered login page the focus goes to the field, as in the record form of `karu-admin`.
- **Generators:** an untyped `*_id` with no such model is a `string` column, except `parent_id`, `owner_id` and `*_by_id`, and `make:seeder <Name>` writes `<Name>Seeder` in `<name>_seeder.py`.
- **CLI:** `agents:update` updates an unchanged `AGENTS.md` in place (new apps record what Karu wrote in `.agents/.karu-agents.sha256`), and console tables wrap long values instead of cutting them.
- **Startup:** the `startup.service_unreachable` warning includes the database server's reply.

### Fixed

- **Queues:** the database queue no longer slows down when many jobs wait. Jobs whose worker died now go before the waiting ones.
- **Queues:** a job that finished while the queue was away for a short time doesn't run again, and a Redis client with retries doesn't add a job twice when an answer is lost.
- **Queues:** a worker with older code puts a job or queued listener that it doesn't know back in the queue for up to 10 minutes, so another worker can run it. Every failed job is logged as `queue.job.failed`.
- **Offline forms:** what was typed is kept when the login has expired or only the server is down, after a corrected form people get to the next page as usual, "Correct" is no longer offered where it can't work, and all open pages follow a logout at once. A new React app also asks before a logout deletes forms that aren't sent.
- **Content:** changing the address of a published entry redirects the old address to the new one.
- **Content:** restoring a snapshot never takes a live entry offline, and asks first. To take an entry offline, unpublish it.
- **Content:** tags on right-to-left pages, an untranslated line in the confirmation mail and the wrapping of the studio header. A Markdown sync also reports a file with an invalid `locale:` when the file has not changed.
- **Page builder:** schedule times are shown and entered in `APP_TIMEZONE`, which the screen names, and a newly chosen time that has passed is refused.
- **Page builder:** the Redirects screen shows where addresses start, refuses a redirect that would not work and says when it replaces one. The menu editor shows what is wrong under the refused link (`MenuValidationError.field` of a sublink names its parent).
- **Page builder:** a new block gets its texts in the language of the page, links in your own blocks take the theme's color, deleting an image says where it is used, `pages:*` commands say when a running server keeps the old page, and the new synced section form logs no warnings.
- **Search:** `ilike`, `icontains()`, `where_contains()` and the like ignore the case of every letter on SQLite, not only of A to Z, and an empty query on `PgVectorSearchEngine` lists every document.
- **Validation:** a text with a NUL character is a `422` that names the field, instead of a `500` on PostgreSQL. A `NulCharacterError` from the database answers `400`.
- **Testing:** under `refresh_database()`, `karu.on_finish()` and `request.after_response()` use the transaction of the test instead of waiting on a second connection.
- **Admin:** a time that the clocks skip is refused with the reason.
- **React apps:** new apps keep the keyboard focus over a visit, and `--auth` apps have a "Skip to the content" link.

## [0.0.9] - 2026-12-27

### Upgrading from 0.0.8

1. Upgrade Karu and every `karu-*` package together, for example `uv lock --upgrade-package karu --upgrade-package karu-pages` (name each one you use), then `uv sync`.
2. Run `migrate`. `karu-pages` (which `karu-content` includes) adds four columns to `pages_snapshots`. A snapshot taken before holds one copy, usually the draft, so restoring it brings that copy back as unpublished changes or a draft.
3. Run `uv run karu agents:update` (merge `AGENTS.md.new` if it writes one), then your tests.
4. **Check your public pages, they look different.** Blocks of `karu-pages` keep to the page's margins and spacing, headings sit closer to their text, call-to-action banners have a thin edge, a logo is no longer followed by the brand's name, image and video blocks without a file are left out, and a natural-size picture is no longer enlarged. Article and list pages of `karu-content` use your brand, and the builder's site header and footer when there is one, which then replaces their own header.
5. **Dates and times from forms** without a time zone are now read in `APP_TIMEZONE`. An API route or plain JSON must name the zone and gets a 422 otherwise (`NaiveDatetime` keeps the clock time). In the content studio, a posted `publish_at` without an offset means `APP_TIMEZONE`, not UTC.
6. **Articles and newsletters are read by CommonMark's rules.** Look over older Markdown: lists can nest, `_x_` is emphasis, backslashes and `&…;` entities are read as such, a list right after a paragraph must start at `1.`, and, unlike in full CommonMark, indented code blocks, underlined headings and `[name]: address` references are still not read.
7. **Lists, feeds and the Content Feed block show one language.** Readers of another one subscribe to the feed with `?locale=`.
8. **If you sync `.md` files,** `content:sync` now refuses a `locale:` that isn't a language code. Like other refused files, it is named and makes the command exit with status 1.
9. **If you translate Karu's texts,** add the new sentences for wrong values, error pages and the team pages to your catalogs. `karu-pages` renamed `is required.`, `is too long.` and `must be a valid email address.` to `{field} is required.` and so on. `i18n:extract` lists what has no translation.
10. **If your app shows refused offline forms itself,** it now shows them twice: every page with `pwa_head()` has its own notice and list. `PWA(form_notice=False)` leaves them out.
11. **If you use `karu-content` collections without `singular`,** they are now called "<label> entry".
12. **If you watch the logs,** a refused WebSocket `Origin` is now `websocket.untrusted_origin` in the app's log, and that and `csrf.session_cookie_missing` are written at most once a minute.
13. **If you published the `layout.html` of `karu-teams`,** check that it works without a signed-in user: a guest who opens an invitation now sees it.
14. **If your app lists a `PagesPackage` after `ContentPackage`,** it no longer starts: that `PagesPackage` was ignored, so the builder let in whoever `ContentPackage`'s `can_edit` did. List it before `ContentPackage`. The same goes for any other package that you list and that another package added first, and for a package of yours that adds one, without `fallback=True`, after another's fallback.
15. Files that `karu new` wrote are yours and don't change. To get the new offline notice, iPhone tip and error page in an existing React app, copy `FlashBanner.tsx`, `InstallApp.tsx`, `usePwa.ts`, `karuPwa.ts`, `pages/Error.tsx` and the `body` rule of `app.css` from a new app.

### Added

- **Docs:** `docs:search` and `karu.docs.read_doc` cover the guides of installed add-on packages.
- **Packages:** `r.packages(..., fallback=True)`, for a package that yours adds only if the app has none.
- **Content:** write entries in several languages, linked with `hreflang`. Pictures and tables in article and newsletter Markdown, with an **Insert picture** button. A confirmation page and a test mail before an issue is sent. `Collection(show_author=...)`. Arabic texts for the studio, public pages and mails.
- **Offline forms:** a notice and a list of the forms that wait or were refused, where a refused one can be opened and corrected. `data-pwa-keep`, `karuPwa.showQueue()`, `data-pwa-queue-open`, `karuPwa.toCorrect()` and `karuPwa.correct()`.
- **Installed apps:** the `data-pwa-push` button says whether notifications are on, off or blocked (`data-pwa-push-status` moves the text). People can close the iPhone install tip.
- **Generators:** `make:model --team` for `karu-teams`, and an `enum` field type, as in `status:enum:draft,paid`.
- **Views:** `asset()` gives a file in `public/` an address that changes with its content.
- **Live updates:** a plain JavaScript client for channels, for pages without a build step.
- **Routing:** `resource()` and `singleton()` on route groups.
- **Dates and numbers:** `karu.dates.from_wall_time()` and `to_datetime_local()`, the `datetime_local` template filter, and `karu.number.file_size(..., decimal=True)`.
- **Strings:** `karu.strings.slug(allow_unicode=True)`.
- **Mail and errors:** `karu.mail.branded_html` and `notice_html`, and `karu.web.BUILT_IN_STYLE_SOURCE` for apps with their own content policy.
- **Admin:** `AdminPages(tenant_names=...)` names the tenants of records. With `karu-teams`, the panel shows team names and offers a list of teams.
- **Teams:** `Role(description=...)`, shown where a role is chosen.
- **Translations:** `i18n:extract` lists the texts of installed packages that lack a translation.
- **OpenAPI:** routes that answer with `ai.chat()` are described.
- **Startup:** a warning for an `APP_ENV` that is nearly `local`, `testing`, `staging` or `production`, such as `prodution`.

### Changed

- **Packages:** an app that lists a package after another package already added one of that type, such as a `PagesPackage` after `ContentPackage`, no longer starts. So does one with a package that adds its own, without `fallback=True`, after another's fallback. The message says what to do.
- **Slugs** of pages, menus, synced sections, entries and tags keep the letters of every script. A title mixing Latin and another script now gives a slug with both, also when such a page bundle is imported.
- **Studio:** Publish and the other buttons save the form first, leaving with unsaved changes warns, schedule dates are picked in `APP_TIMEZONE`, and deleting asks first. The tags field also splits at Arabic and East Asian commas.
- **Newsletter mails** use the site's brand, and issues the content's default language.
- **Messages and error pages** are written in plain words, and a locked-out login keeps the typed email.
- **Page builder:** menus and synced sections are picked from lists (their JSON endpoints also return `last_page`), phone navigation and screens are clearer, and images linked from menus travel with an export.
- **Admin and teams:** clearer empty, error and system pages, menus that match the app's, invitations in the app's brand, and roles that say what they allow. A guest who opens an invitation is told which team and address it is for, so a published `karu-teams` `layout.html` is now also rendered without a signed-in user.
- **Admin and studio** link to each other, and the builder links to the studio.
- **New apps:** React apps look and behave like server-rendered ones, signed-in users start on a dashboard, and headings, lists and file inputs are styled, with `secondary` and `danger` buttons.
- **Generators:** `*_id` fields get a foreign key when the model exists, `make:test` requests the handler's own route, and factories name only people like people.
- **CLI:** `karu new` prints the app's address and says what Redis and agents need. `karu new` refuses `karu-content` as an app name.
- **`TrustHosts`** logs `http.untrusted_host` when it refuses a host.
- **API reference pages** follow a dark system, and Scalar's developer tools and telemetry are off.
- **AI:** errors of an invalid chat request name the fields that were sent.

### Fixed

- **Content:** collection names, field names, descriptions, placeholders and select options are translated where they are shown. Mark yours with `gettext_noop()` and run `i18n:extract`.
- **Content:** a mistyped placeholder in a feed description no longer breaks the feed.
- **Page builder:** restoring a snapshot or rolling back an import no longer publishes unpublished edits.
- **Content:** an ended session no longer loses what you wrote, and a schedule date or cover address that can't be read is refused at the field instead of dropped.
- **Content:** videos play, the feed and signup blocks are styled and hide their spam trap, right-to-left pages no longer scroll sideways, newsletter links to your own site work, and mails in a language the app lacks use the default one.
- **Offline forms:** a form with a file or password stays on screen with "Try again", a queued edit form keeps its values, nothing is queued twice, forms are sent in order as soon as the server is back, and their "Saved." no longer appears on a later page.
- **Phones and right-to-left languages:** the screens of the admin, studio, builder and published pages fit and point the reading way.
- **Dates:** a `datetime-local` value in a `timestamp_tz` column is no longer a 500, and the admin refuses a time that the clocks skip.
- **Admin:** deleted records show their name, an expired page offers "Try again", and a delete says it can be refused.
- **Teams:** the only owner is no longer offered a change that would be refused.
- **Page builder:** with a standard-library logger, the warning for a page that is too large to render no longer fails.
- **Models:** `mypy` accepts an app's models.
- **Page builder:** restoring a snapshot never takes a live page offline: a copy of a draft comes back as unpublished changes. A restore that changes a live page's address redirects the old one.
- **React apps:** new apps show times in `APP_TIMEZONE`, the zone forms are read in, and name the zone.

## [0.0.8] - 2026-12-26

### Added

- **Installable apps (`karu.pwa`):** `Options(pwa=PWA())` with `{{ pwa_head() }}` in the layout makes an app installable: a web app manifest in the language of the page, icons drawn from the brand, a service worker and an offline page. Only `immutable` and `public` responses are kept on the device, never the pages of signed-in users. `data-pwa-install`, `data-pwa-share` and `data-pwa-offline` add controls without a script of your own. New apps from `karu new` and the starter have it on, with an install button, the steps for an iPhone and a notice when there is no connection; `--api` apps and existing apps are unchanged. The pages of `karu-admin`, `karu-teams`, `karu-pages` and `karu-content` join the installed app when the app sets `pwa`. In layouts of your own, `pwa_head()` takes `brand=` and `language=`. See the new guide "Installable Apps".
- **Forms that wait for a connection (`karu.pwa`):** a form with `data-pwa-queue`, or one that a script gives to `karuPwa.queue()`, is kept on the device when the server can't be reached, and sent when it answers again. It is sent only while the same user is signed in, with a fresh CSRF token, and deleted when that user logs out. The new middleware `OncePerSubmission()` handles a form once, also when the browser has to send it twice; new apps have it. Forms with passwords, files or card numbers are never kept.
- **Sharing into the app (`karu.pwa`):** `PWA(share_target=ShareTarget("/share", files=("image/*",)))` puts an installed app in the share menu of the device. Your page gets text and links in its query, and files in `<input type="file" data-pwa-shared-files>` or from `karuPwa.sharedFiles()`.
- **Push notifications (`karu[push]`):** a notification with `via()` `"push"` and `Notification.to_push()`, which returns a `PushMessage`, reaches the browsers and installed apps of a user, also when they are closed. `PWA(push="/push-subscriptions")`, `push_subscriptions_migration()` and the handlers in `karu.pwa.push_subscriptions` turn it on, and a button with `data-pwa-push` lets people choose. The keys come from `APP_KEY`, the addresses of devices are encrypted, and a logout or a new password deletes them. `app.push` stores and forgets devices, and `client.fake_push()` records messages in tests. `contract_notification_channel` now also calls the `prepare_queued()` of channels that have one and checks that the result is JSON. See "Installable Apps".
- **HTTP client:** `public_only(hide_urls=True)` keeps the path and query of addresses that are secrets out of the logs of `httpx2`.
- **Auth:** `ModelUsers.find_by_ids(user_ids)` loads multiple users in chunked primary-key batches.
- **Benchmarks:** added `benchmarks/admin_cpu.py`, `benchmarks/teams_cpu.py`, and `benchmarks/scaling_cpu.py` covering `karu-admin`, `karu-teams`, large route tables, and large database tables.
- **Logs:** a warning line for a failed login, for a login refused by the attempt limit and for the first request of a window that `Throttle` answers with `429`. See "Security Events" in the deployment guide.

### Changed

- **Page builder:** links to shared previews made before this version stop working. Share the page again.
- **Page builder:** the content of a page, its header and its footer each render at most 2,000 blocks and about 5 MB of HTML. The rest is left out, with a warning in the log, and synced sections nest up to 20 levels.
- **Page builder:** canonical addresses, `og:url` and the sitemap use `APP_URL`, whichever host was asked for. Check that it is right in production.
- **Dependencies:** Karu needs `python-multipart>=0.0.31`, and `karu[mail]` needs `aiosmtplib>=5.1.2`.
- **CLI:** new apps keep every env file except `.env.example` out of git. Add `*.env`, `.env.*`, `.envrc` and `!.env.example` to the `.gitignore` of older apps.
- **Admin, page builder and content studio:** their sign-in pages take 20 attempts a minute from one network. Behind a proxy, set `TRUSTED_PROXIES`, or all visitors count as one.
- **Content:** an address gets at most three newsletter confirmation mails a day, and the public signup stores and mails it in the background, after the answer. `subscribe()` raises `ValueError` for an invalid address.
- **Content:** `karu_content.caching.current_generation()` returns two counters, and `put_cached_payload()` takes the `generation` from before the content was read.
- **Database:** new SQLite tables made with `t.id()` never give the id of a deleted row to a new one, as on PostgreSQL. Existing tables stay as they are. To change one, declare its id again in a migration: `await s.alter("posts", lambda t: t.id().change())`.
- **Search:** a second `where()` on the same field with another value raises `ValueError` instead of replacing the first one. The same value again is fine.
- **Database:** every PostgreSQL connection uses the session time zone UTC, so every stored moment can be read again. If your server, role or `DB_URL` sets another zone, this changes the result of raw SQL such as `now()::date`, of `where_date()` on a column with a time zone, of storing a date with a time zone in a column without one, and of storing or comparing text or a date without a time zone in a column with one. Name the zone where you need it: `(now() AT TIME ZONE 'Europe/Berlin')::date`. A migration that turns a `timestamp` column into `timestamp_tz` reads the stored values as UTC. If they are in another zone, name it, for example `change(using="starts_at AT TIME ZONE 'Europe/Berlin'")`.
- **Requests:** a JSON body with more than 200,000 values is answered with `413`. Raise it for a route with `Limits(max_values=...)`.
- **Performance:** `TrimStrings` and `ConvertEmptyStrings` are several times faster on large JSON bodies.
- **Admin:** columns with names such as `totp_seed`, `verification_code`, `two_factor_code`, `encryption_key` or `jwt` are left out unless `columns` lists them.
- **AI:** `ai.chat()` refuses a message with a file given by its address with a 422. Files sent inline, as `useChat` does, work as before. Pass `allow_remote_files=True` to accept addresses.

### Fixed

- **Page builder and content:** messages with numbers or names in them, such as the summary of an import or a restore, show those values instead of `%(count)d`.
- **Page builder:** **Check export** on the Sync & Import page lists images that an export would leave out, and what of it is over the limits of an import.
- **Page builder:** an import updates a published page whose unpublished edits match the bundle. It was reported as unchanged, so visitors kept the older copy. A rollback of the import brings that copy back.
- **Page builder:** imported synced sections, and the copies kept of replaced ones, fire `SyncedBlockSaved`.
- **Page builder:** an import no longer stores the images of entries it skips.
- **Page builder:** a failed import no longer deletes the images it stored, which another import or an editor may be using by then.
- **Page builder:** `pages:export` warns when a bundle is larger than an import takes.
- **Page builder:** an import as drafts says why it created no `site-header` or `site-footer` synced section. The report lists them in `synced_held`.
- **Page builder:** `/?locale=xx` keeps the other query parameters when it redirects to the default homepage.
- **Page builder:** snapshot previews mark the current page in menus.
- **Requests:** a NUL character (`%00`) in a path or query is refused with a `400` before global middleware and routing, instead of a `500` when it reached a query on PostgreSQL. A WebSocket handshake with one never reaches its handler (close code `1008`). The health and readiness probes still answer.
- **Admin and ORM on PostgreSQL:** deleting, restoring or changing a record in the panel no longer fails with a `500` when its model, or a model that it loads with a join, has a relation with `lazy="subquery"`. `ModelUsers.mark_email_as_verified()` no longer fails for such a user model, or for one with `with_polymorphic="*"`. The row is now locked by a query that loads no relations.
- **Content (`karu-content`):** pages name their real language and direction of text, and have the icons of the brand.
- **Phones:** the default screens fit an installed app and a small phone. In new apps, headers, page tops and flash messages stay clear of the notch and home indicator, and long words wrap instead of scrolling the page sideways; an app you already have keeps its own copies of these files. In `karu-admin`, links that stand alone are finger-sized and the "No access" page leads back to the site. In `karu-pages`, published pages respect the safe areas, wrap long words, have larger touch targets and keep the end of a tall menu under a sticky header in reach, and the builder links back to the site. The header of `karu-teams` stays below the status bar. In `karu-content`, long titles and tables no longer widen the page, and the login form offers saved passwords and a way back.
- **Teams (`karu-teams`):** `members_of()` and `invitations_of()` now batch user lookups via `ModelUsers.find_by_ids()` instead of issuing per-row `N+1` queries.
- **Routing:** `validate_routes()` and `CompiledRouter.match()` now use segment tries instead of `O(N^2)` pairwise conflict scans and `O(N)` linear dynamic route scans.
- **Page builder (`karu-pages`):** `sitemap.xml` now projects only URL metadata columns and caches the rendered XML with generation-based invalidation; `render_page()` shares a single read-only session across page and redirect lookups and caches resolved redirects.
- **Content (`karu-content`):** public collection index, RSS/Atom feeds, and `content-feed` block queries defer unused large columns (`body_markdown`, `blocks`, `fields`).
- **Core:** `karu.__init__` lazily loads submodules and top-level re-exports via PEP 562 `__getattr__`, avoiding eager imports of `karu.testing` and `karu.openapi` on production startup.
- **Models:** raw SQL in a condition of a query in a session, such as `where(text("a = 1 OR b = 2"))`, is put in parentheses, so it stays within the filters for the current tenant and for deleted rows.
- **Login:** the login of a user without a password, as with social login, ends with the account, also when SQLite gives its id to a new one. These users log in once more after the update. It needs a `created_at` column on the user model.
- **Email verification:** a link is refused if the address of the user was changed meanwhile. `ModelUsers.mark_email_as_verified()` returns whether it stored the verification, and your own `EmailVerifier` can return `False` too.
- **CSRF:** the check reads the token of a JSON body without running the input transforms on all of it.
- **Page builder:** a link to a shared preview opens only the page it was made for, a page that changes while someone loads it no longer stays in the cache as it was, and rich text drops NUL characters.
- **Logs:** the row that a PostgreSQL error quotes is redacted, and so are the values in its `Key (…)=(…)` text when a column has a secret name.
- **Logs:** the console format shows control characters as text and indents the next lines of a message.
- **Logs:** an app keeps serving when its log stream can't be written, such as on a full disk.
- **Dates:** PostgreSQL refuses a moment outside the years 1 to 9999 in UTC, as SQLite did, and one that `APP_TIMEZONE` would move out of them is shown in its own time zone instead of raising an error.
- **Database:** `where_full_text()` on SQLite takes any number of words and no longer slows down with each one.
- **HTTP client:** `max_response_bytes()` also applies to redirects that are followed, and `with_url_parameters()` refuses a value that makes an empty, `.` or `..` path segment.
- **AI:** `ai.chat()` counts YAML, TOML and other text files towards `max_message_length`, however their type is written.
- **Page builder and content:** long Markdown texts with many links or much code render quickly, a link's address can hold pairs of parentheses, and Markdown in `karu-content` drops NUL characters outside code blocks.
- **Content:** unpublishing an entry also cancels its planned publication, and an entry restored from a snapshot is only published on schedule if that moment is still ahead.
- **Content:** on PostgreSQL, edits of an entry at the same moment wait for each other, so that every one of them is kept in a snapshot, and a newsletter issue no longer changes once it is being sent.
- **Page builder and content:** a link or image address that is malformed is refused like other unsafe ones instead of raising an error.
- **Content:** number fields refuse `nan` and `inf`, dates outside the years 1 to 9999 and image addresses over 500 characters are left out, and an issue is sent when its subject has a line break.
- **Content:** an entry that changes while someone loads it no longer stays in the cache as it was, a changed synced section shows at once, and page numbers past the last one are not cached.
- **Content:** nested synced sections of an entry are read once each, and one that holds a component with `cache=False` keeps the entry out of the cache at any depth.
- **Content:** search takes `%` and `_` as they are and looks at the first 200 characters.
- **Content:** newsletter addresses are stored without comments, and ones that are too long are refused.
- **Content:** feeds leave out characters that XML can't have.
- **Content:** a newsletter issue reaches all its subscribers, however many there are. `content.send_newsletter_issue` sends for about 30 seconds and queues the next job for the rest, and no longer depends on `QUEUE_TIMEOUT`. A mail that takes over 60 seconds counts as failed, and one that a killed worker left behind no longer keeps the issue in `sending`. An issue that is stuck from before continues when you dispatch `send_newsletter_issue(issue_id)` again.
- **Mail:** links in `List-Unsubscribe` and the other `List-*` headers stay readable for mail apps when they are long.
- **AI:** `ai.chat()` runs a tool that needs approval once for each approval, also with several server processes and when the run fails or is stopped. `ai.messages()` shows a call that no longer waits for an answer as interrupted.
- **Content:** `content:sync` reads only files inside the content directory, also when a link points elsewhere, reports a file it can't read or parse instead of stopping, and keeps the entries of directories that it can't read or that are links.

### Documentation

- The samples for AI tools, broadcast channels and the page builder check what the signed-in user may see or change, and the guides say that an open `event_stream()` isn't checked again after a logout or a lost right.
- **Guides:** match social logins by email only to accounts with a verified address.
- **Guides:** an app with several user classes passes `ai.chat()` and `ai.messages()` a `scope=` with the class in it, because `ai.user_scope()` holds only the id.

## [0.0.7] - 2026-12-26

### Added

- **Content & newsletter (`karu-content`):** new optional package providing typed multi-collection content (`Collection`, `Field`, `ContentEntry`, `ContentTag`) for articles, news, assets, forms, and custom types; dual authoring with Markdown (in `/content-studio` or synced from `.md` files with YAML/TOML frontmatter via `content:sync`) or inline `karu-pages` visual Page Builder blocks (including live `form` blocks with shared `karu-pages` submission handling); automatic and manual snapshots with preview, single-entry restore, and atomic batch rollback (`/content-studio/snapshots`, Page Builder History tab, `content:snapshots`, `content:snapshot`, `content:rollback`); public SSR & feed caching (`cache_ttl`, weak `ETag`/`304`, O(1) generation invalidation); RSS 2.0 and Atom 1.0 feeds; scheduled publishing; `content-feed` and `newsletter-signup` Page Builder components; and a self-hosted newsletter with double opt-in, RFC 8058 one-click unsubscribe, and idempotent queued delivery (`content.send_newsletter_issue`).

## [0.0.6] - 2026-12-26

### Added

- **Migrations:** `karu.queue.queue_migration()` and `karu.cache.cache_migration()` factories drop straight into `MIGRATIONS`, matching `workflows_migration()`, `features_migration()`, `notifications_migration()`, and `search_documents_migration()`.
- **Testing:** `TestResponse.assert_unprocessable()` asserts HTTP `422`, and `QueueFake.assert_pushed_on(queue, job_cls, predicate=...)` accepts an optional predicate.
- **Validation:** `FileRule` exposes read-only `mimes`, `extensions`, and `accept` properties (and `ImageRule` exposes `DEFAULT_MIMES`).
- **Admin:** `Resource(choices=...)` renders constrained columns and `Enum` values as `<select>` dropdowns in forms, validates submissions, and displays human labels in list and detail views. The `/admin` overview also includes a `Resources` quick-links section, and both the admin shell and login page link back to `/`.
- **Page builder:** the Studio desktop toolbar has `Components` and `Inspector` collapse toggles so multi-column desktop layouts can be previewed at full width.
- **Models:** `orm.TenantOwned` keeps the rows of companies, teams or other tenants apart. The queries, relations and bulk statements of a session reach only the current tenant's rows, new rows get the tenant, and what can't be limited raises an `orm.TenantError`. `Unique` and `Exists` follow it, `orm.all_tenants()` turns it off for a block, and `contract_tenant_owned` checks it in tests. See "Rows of separate tenants" in the models guide.
- **Roles and permissions (`karu-teams`):** a new optional package. Define roles in code with `TeamsPackage(roles=(Role("staff", "app:operate"),))`, give them with `teams:grant <email> <role>` or `grant_role()`, and ask with `can("app:operate")` in `authorize()`, `AdminPackage(can_operate=...)` or `PagesPackage(can_edit=...)`. Run `karu migrate` for the tables of the package.
- **Teams (`karu-teams`):** groups of users with records of their own. Give a model the mixin `TeamOwned` and a route `InTeam()`, and its queries only find the records of the team in the address. `team_can("projects:edit")` asks for the role in that team, `as_team()` names the team in jobs, and `create_team()`, `add_member()`, `change_role()`, `remove_member()` and others manage teams. Check your models with `contract_team_models()` from `karu_teams.testing`.
- **Invitations (`karu-teams`):** `invite(team, email, role, by=user)` mails a link that works once and for 7 days, only for an account with that address. When a member leaves, is removed or gets another role, the open invitations that they sent and may not send any more are deleted, and `teams:prune-invitations` deletes those that expired more than 30 days ago.
- **Team pages (`karu-teams`):** at `/teams`, members see and make teams, invite people, give them other roles or remove them, and rename, leave or delete a team, each as far as their role allows. `/join` answers an invitation. The pages work without JavaScript, in Jinja and in React apps, with the app's brand and in English and Spanish. `TeamsPackage` takes `pages`, `home`, `can_create`, `session` and `invitation_url`.
- **Teams in the admin panel (`karu-teams`):** `AdminPackage(pages=teams_pages())`, with `teams_pages` from `karu_teams.admin`, adds **Teams**, to find, rename and delete teams and manage their members, and **People and roles**, to give and take away roles in the whole app. Only operators see them, and each change is in the panel's history. `karu-teams` works without `karu-admin` too.
- **CLI:** `karu new <name> --auth --teams` makes an app where people make teams and invite each other. The roles are in `app/roles.py`, which `contract_app_structure` accepts, and with `--admin` the panel gets the pages for teams and roles.
- **Admin:** other packages and apps can add their own pages to the panel with `AdminPackage(pages=(AdminPages(...),))`. They run behind the panel's sign-in, CSRF check and content policy, and only operators see them unless `can_view` says otherwise. `karu_admin.page()` renders inside the panel, and `karu_admin.record_change()` writes to its history.
- **Admin:** a `Resource` of a model with `orm.TenantOwned` shows and changes the records of all tenants. It needs an explicit `can_view`, or the app doesn't start. A new record asks for its tenant, a saved one keeps it, and what it refers to must belong to the same tenant, unless `across_tenants=` names the field. Wrap `Unique` and `Exists` in its `rules` with the new `in_tenant()`. See "Rows of separate tenants" in the README of `karu-admin`.

### Fixed

- **Page builder:** `/builder` search wraps cleanly on narrow mobile viewports with 44px hit targets, all management views share one consistent top navigation bar, and built-in form confirmation banners (`#kp-sent-*`) are exposed to screen readers (`role="status" aria-live="polite"`).
- **Admin:** mobile header no longer wraps `Sign out` or leaves it visible beside the open menu drawer; 5-column desktop tables fit at `1280px`; textareas, non-nullable boolean defaults, resolved FK labels, and `accept` attributes on file uploads are improved; active nav/tabs and sorted headers expose `aria-current`/`aria-sort`; create labels read `New {singular}`.
- **Errors:** built-in `419` HTML error pages keep `<title>` and `<h1>` concise (`Page Expired`), place debug hints in a secondary paragraph, and wrap long tokens cleanly inside the error card.
- **Auth:** `auth.require_user(User)` raises `ForbiddenError` (403) instead of `TypeError` (500) when called with a program `ApiToken` that has no user.
- **Head:** `Head.title()` no longer duplicates `site_name` when the page title equals `site_name`.
- **Search:** `DatabaseSearchEngine` (and `PgVectorSearchEngine`) accepts `db_or_app=None` and resolves the bound app's database lazily so `Options(search_engine=DatabaseSearchEngine(...))` works as documented.
- **Testing:** `HttpFake.fake()` rejects `HttpFake` instances and other invalid responders immediately with `TypeError` instead of silently letting nested `http.sequence(...)` calls register a `"*"` wildcard.
- **Scaffolds:** Jinja2 `partials/field.html` uses `old(name, value)` so edit forms preserve submitted input on validation errors; `layouts/base.html` renders `flash("status")` and a default inline SVG favicon fallback; React `FlashBanner` renders `flash.status`, adds a dismiss button, and sits at `bottom-4` so it never occludes top navigation; `DateTime.tsx` exports both named and default `DateTime`; `--api` `AGENTS.md` omits `web.py`; Jinja2 `--auth` `dashboard.py` docstring matches Jinja2.
- **Schedule:** `schedule:list` uses a consistent `—` placeholder across all empty columns.
- **Scaffolds:** in an app made with `karu new --auth`, the link that verifies an address leads to the page that the visitor wanted before signing up, and no longer always to the dashboard. In an app you already have, use `redirect_intended(request, "/dashboard")` in `app/handlers/email_verifications.py`.
- **Scaffolds:** `karu new` refuses the names of Karu's own packages, such as `karu-admin`, because such an app can't install the package.
- **Admin:** a checkbox keeps its size beside a long label.
- **Background tasks:** `app.wait_background()` without a timeout no longer hangs with a busy CPU when a task has just finished. If the waiting is cancelled, the background tasks go on, as they already did with a timeout.
- **Mail:** a subject, the name of a sender or recipient and the name of an attachment arrive as they were typed. Text in the form of an encoded word, such as `=?utf-8?q?=41?=`, was shown decoded. Karu now puts an invisible space into it.

### Changed

- **Search (`DatabaseSearchEngine`):** faster SQLite filtering and full-text search using native `json_type()`/`json_extract()` for simple filter keys and unrolled `lower()`/`instr()` for ASCII queries (keeping `karu_lower()` for Unicode queries and `json_each()` for complex keys or queries with over 16 words), and single-query pagination totals via `count(*) OVER ()` on both SQLite and PostgreSQL.
- **OpenAPI:** `generate_openapi()` caches parsed handler AST and closure lookups within a single generation pass instead of re-parsing shared helpers for every route.

## [0.0.5] - 2026-12-25

### Upgrading from 0.0.4

- **Upgrade the packages together.** `karu-admin` and `karu-pages` require exactly this version of `karu`.
- **Set `APP_KEY` in production, and `DB_URL` if the app uses a database.** An app that runs with `APP_ENV=production` (also the default) no longer starts without what it needs; see "Production startup" below. On a developer's machine set `APP_ENV=local`.
- **Check how your app looks.** The default theme and the pages of `karu-pages` changed. "Brand" below has the values that keep the old default theme. `karu-pages` pages had colors of their own before (accent `#2257bf` and `#6ea0ff`, background `#ffffff` and `#0f1115`, radius `0.75rem`), which those values don't restore.
- **If you built your login from the older "Build Login" guide,** move the password reset token from the path to the query string: change your route to `/reset-password` and read the token with `request.query_params.get("token", "")`.
- **If you use `karu-admin`,** run `karu migrate`: it has a new table for the setup wizard.
- **Your standards test may fail on unused files.** Delete them or list them in `exempt`; see "Testing" below.
- **Update tests that assert message texts.** Validation messages and the message for an expired form changed.
- **If you use `karu-pages`,** run `karu migrate` (new `pages_menus`, `pages_chrome`, and per-page `header_slug`/`footer_slug` columns). Published pages have no session any more, and contact forms need `TRUSTED_PROXIES` behind a proxy. A synced section named `site-header` or `site-footer`, also with a language such as `site-header-de`, now shows on published pages as fallback when no default `SiteChrome` exists. See "Page builder" below.

### Added

- **Page builder:** reusable 2-level navigation menus (`PageMenu`, `/builder/menus`), Studio-edited named headers and footers (`SiteChrome`, `/builder/chrome`) with responsive zero-JS `navbar` and `footer` blocks, per-page header/footer overrides (`Site default`, named variant, or `None`) with fallback to `site-header`/`site-footer` synced sections, multi-layer per-`App` L1 + shared L2 `karu.cache` caching (`chrome_cache_ttl`), and SSR helpers (`get_menu`, `render_menu`, `get_header`, `render_header`, `get_footer`, `render_footer`, `get_site_chrome`).
- **Generators:** `make:agent`, and `make:handler --actions` for JSON handlers.
- **CLI:** `karu new --admin` creates an app with the `karu-admin` panel at `/admin`.
- **`karu agents:update`:** updates an app's `AGENTS.md` and agent skills after an upgrade. See "Upgrading" in the getting started guide.
- **Testing:** `app/blocks/` is a standard folder of an app.
- **Admin:** first-run setup wizard at `/admin/setup` and `admin:setup` CLI command. Until the first admin is set up (with the default `is_member` access rule), `/admin` leads to `/admin/setup` to check readiness (`karu migrate`) and guide setup. `admin:setup` prints a 30-minute one-time signed link that creates the first admin account (or signs in with an existing account), records setup completion in `admin_setup` (`admin_0004_create_setup`), signs the admin in, and permanently closes `/admin/setup` (`404`). `admin:grant` also closes setup.
- **Brand:** new `ThemeTokens` colors `on_danger`, `success`, `success_surface`, `warning`, `warning_surface`, `field_border` and `accent_surface`, and the calculated CSS properties `--karu-accent-hover` and `--karu-focus`. In debug mode, `serve` warns (`brand.low_contrast`) about hex brand colors that are too hard to read, and `karu.brand.contrast_problems()` and `contrast_ratio()` check them in your tests.
- **Metrics:** `queue:work --metrics-port=9100` serves the worker's own metrics, so that Prometheus sees the `processed` and `failed` counts of `karu_queue_jobs_total`. The new gauge `karu_queue_failed_jobs` reports the stored failed jobs of each queue connection that several processes share, also in the web server's `/metrics`. A gauge is left out while its store doesn't answer, instead of repeating the last number.
- **Scaffold:** `karu new --auth` starts a React or `--jinja` app with sign-up, login, email verification and password reset, with their pages and tests. The "Build Login" guide explains them, and how to add them to an existing app; it no longer has you copy the code by hand.
- **Scaffold:** `karu new --api` starts with the token table, a `GET /api/current-token` route that needs a token, and rate limits around it.
- **Scaffold:** new apps have a `Dockerfile` and a `.dockerignore` that keeps `.env` out of the image. See "Containers" in the deployment guide.
- **Scaffold:** new React apps have `resources/js/lib/karuChannels.ts`, a typed client for channels, presence and broadcast notifications. It shares its socket with live props.
- **API tokens (`karu.auth`):** hashed tokens with scopes, an expiry, the last use and optionally a user they act for. `create_api_tokens_table()` makes the table, `via(api_token)` signs requests in, `RequireTokenScopes` and `token_allows()` check scopes, `app.api_tokens` creates and revokes tokens, and so do the commands `token:create`, `token:list`, `token:revoke` and `token:prune`. OpenAPI lists the scopes of each route, and `acting_as(user, scopes=[...])` signs in with a token in tests.
- **Queue:** `queue:show` prints a failed job's ID, arguments, attempts and request ID, and `queue:failed --json` has `job_id`, `attempts` and `request_id`. `FailedJob` has the same fields, and `without_secrets()` returns it as people may see it.
- **Queue:** every line that is logged while a job runs has its `job` and `job_id`, and the `request_id` of the request that dispatched it.
- **Queue:** `@job(dont_retry=SomeError)`, with an exception class or a tuple of them, fails a job at once after an error that another try can't fix.
- **Feature flags:** the commands `feature:override` and `feature:reset` switch a flag from the command line. They need a shared store, such as `FEATURE_STORE=database`.
- **Views:** the `strftime` filter shows a moment in `APP_TIMEZONE` and needs no Babel: `{{ booking.starts_at|strftime("%d.%m.%Y %H:%M") }}`.
- **Testing:** `client.as_browser()` makes `TestClient` ask for pages, as a browser does, so guests are redirected to the login page instead of getting `401`. The tests of new apps run in a time zone other than UTC, so they notice times that aren't converted.
- **Generators:** a `time` field type. A field can no longer be named `time`.
- **Docs:** a new guide, `theming.md`, explains how to set your brand and keep pages easy to read and use, with example brands. The skills of new apps have the same rules.
- **Admin:** records are named by their title (`Resource(title=)`, by default `name`, `title` or `label`) in headings, lists, references and the history, references can be chosen by name and searched by it, and `Resource(singular=)` names one record.
- **Admin:** forms can take files: `Resource(uploads={Post.image: Upload("posts", rule=ImageRule(...))})` stores the file and saves its path in the column.
- **Admin:** before a record is deleted, a page of its own says how many other records go along with it, by the database's cascades and by the models' relationships.
- **Admin:** the panel's menu links to the page builder when the app has it, and the builder's header links to the panel when the app adds `AdminPackage`.
- **Page builder:** a site header and footer (synced sections `site-header` and `site-footer`), and a `site-menu` block.
- **Page builder:** exports include images, synced sections, the homepage mark and canonical URLs. The bundle format is now version 2, which older releases refuse. The size limit went from 10 MB to 100 MB, held by the upload limit in the web import.
- **Page builder:** `BlockContext.locale`, `page_locale` in block templates, `render_blocks(locale=...)` and `Component(cache=False)`.
- **Page builder:** `PagesPackage(form_throttle=..., form_notify=...)`, and errors at each field in the contact form and in its JSON `errors`.

### Changed

- **Logging:** the text of a Pydantic `ValidationError` keeps the field, the reason and the type of the input, and the input itself is redacted, in logs, traces, debug pages, the console and the admin panel. `scrub_value()` does the same.
- **Console:** `workflow:inspect` and `schedule:run` leave out what the log leaves out, and so does the traceback of a command that fails. `karu.run()` returns `1` for such an error, unless `sys.excepthook` was replaced.
- **Generators:** `make:notification` and `make:workflow` add the migration for their tables if the app's code has none.
- **Queue drivers:** `contract_queue_driver` now requires `pop()` to return the new `JobEnvelope.traceparent` and `request_id`, and checks `failed_count()` against `failed_jobs()` where a driver has it. A driver of your own that stores the fields one by one needs the two new ones.
- **Testing:** `contract_app_structure` reports pages, `pages/` templates, policies and builder blocks that nothing uses. An app that has some will see its standards test fail until it deletes them or lists them in `exempt`.
- **Page builder:** synced sections are edited in the visual editor instead of as JSON. The builder's `POST /synced-blocks/{id}/update` form route is now `PUT /synced-blocks/{id}` with a JSON body.
- **Errors:** an expired form now says "This page expired. Please try again." instead of "CSRF token mismatch.", in JSON answers too. The `X-CSRF-Error` header and the status (419) are the same.
- **Brand:** the default theme has a new look: a blue-green accent on cool grays, with slightly rounder corners. **Apps that don't set these tokens change color when they upgrade.** To keep the old look, pass `ThemeTokens(bg=ColorPair("#f8fafc", "#0f1419"), surface=ColorPair("#ffffff", "#171d24"), surface_subtle=ColorPair("#f1f5f9", "#1e2630"), border=ColorPair("#dce3ec", "#2b3544"), ink=ColorPair("#0f172a", "#eef2f7"), ink_muted=ColorPair("#4b586c", "#98a6b8"), accent=ColorPair("#1d4ed8", "#60a5fa"), on_accent=ColorPair("#ffffff", "#09111f"), danger=ColorPair("#be123c", "#fb7185"), danger_surface=ColorPair("#fff1f2", "#3b1320"), radius="0.5rem")` to your `Brand(tokens=...)`.
- **`karu new --jinja`:** new apps have a page header with the brand's logo or name, and styles for forms, cards, messages and buttons. The defaults use `:where()`, so any class of your own overrides them.
- **Admin:** by default only an operator (`can_operate`) may now change, delete or restore someone else's account if it can use the panel, and only an operator may give an account access to it. Before, anyone who could edit users could take over such an account.
- **`karu new`:** new React apps style plain forms, buttons, links and messages that have no `class`, so plain forms, such as a login form, are ready to use. `app.css` has utilities for the new brand colors, and the welcome page is simpler.
- **Admin:** the panel uses the new brand colors for field borders, hover, the current menu item, messages and delete buttons.
- **Packages:** every release now publishes `karu`, `karu-admin` and `karu-pages` under one version, and `karu-admin` and `karu-pages` require exactly that version of `karu`. Upgrade them together, such as with `uv lock --upgrade-package karu --upgrade-package karu-admin`.
- **`karu new`:** React and `--jinja` apps answer `/ready`, which checks the database, as `--api` apps do. Their `.env` names the SQLite database for it.
- **Production startup (breaking):** with `APP_ENV=production`, which is the default when `APP_ENV` is unset, the web server, `reverb:start`, `queue:work`, `schedule:work`, `schedule:run` and your own commands with `with_ticks` no longer start without `APP_KEY`. An app with migrations or a database-backed driver also needs `DB_URL`. Before, they started, on the default SQLite file when `DB_URL` was unset; only the web server warned about an empty `APP_KEY`. To keep SQLite, set `DB_URL=sqlite+aiosqlite:///storage/karu.db`. On a developer's machine set `APP_ENV=local`.
- **"Build Login" guide:** the link in a password reset mail has its token in the query string, which Karu's request log leaves out, instead of in the path. If you followed the older guide, change your route to `/reset-password` and read the token with `request.query_params.get("token", "")`.
- **Validation:** messages name fields one way. Underscores become spaces (`The first name field is required.`), and Pydantic's messages name their field (`The quantity field: Input should be greater than 0`). Tests that assert the old text need updating.
- **Validation:** `FileRule` and `ImageRule` give the size limit in readable units (`must not exceed 2 MB`) instead of bytes. Apps with translations have a new message to translate: `The {field} must not exceed {size}.`
- **HTTP client:** the messages of `HttpClientError` and `HttpConnectionError` now name the method and host of the request, such as `HTTP request failed with status 500 (POST api.example.com).`. A connection error without a text of its own no longer quotes the whole URL.
- **`serve` and `reverb:start`:** a server that can't start exits with code 1, not 3.
- **Mail:** the password reset and email verification mails also have an HTML version, with a button and the name and colors of your brand. The plain text stays, and `template=` still replaces the HTML.
- **Errors:** the built-in error pages have the look of your brand and a link to your first page. The debug page is styled too, fits a phone and has a dark mode, and so do the pages behind the links that resume a workflow.
- **`karu new`:** `--ssr` is now `--jinja`. The old name still works for now.
- **`karu new --redis`:** new apps use Redis for the queue, the cache and broadcasts (`QUEUE_DRIVER`, `CACHE_DRIVER` and `BROADCAST_DRIVER`). Jobs no longer run inside the request, so keep `queue:work` running next to the server.
- **`karu new`:** `karuLive.ts` in new apps now needs `karuSocket.ts` beside it. To update an older app, copy `karuLive.ts`, `karuSocket.ts` and `karuChannels.ts` together.
- **Generators:** `make:model` and `make:migration` write `on_delete="restrict"` for a required relation instead of `"cascade"`. Migrations you already have are unchanged.
- **Generators:** `make:model` writes the length of a `string` column into the model. Factories give an end a later time than its start, and integers from 1 to 100.
- **Generators:** `make:model User` writes a user that can sign in. It refuses fields that would replace the login's members.
- **Admin:** short text columns are asked for in one line instead of a text area, and what a model's `@validates` methods refuse is shown at its field.
- **Page builder:** published pages use the colors, corners, font and icons of your `Brand`, so sites made with `karu-pages` look different after an upgrade. The styles of the blocks are in a CSS layer, so a rule in your own stylesheet wins over them without `!important` or a stronger selector.
- **Page builder:** the editor, login and lists use your `Brand` too. Fields are easier to see and don't make iPhones zoom in.
- **Page builder:** published pages and the mounted homepage have no session, so they can be cached. In a custom `public_template` or component, `csrf_field()`, `flash()` and the signed-in user are not available, and the block template helpers `form_flash` and `form_csrf_field` are gone. The language of a page follows the page, not a saved choice.
- **Page builder:** contact forms are refused (403) when sent from another website or a sibling subdomain, and limited to 10 attempts in 10 minutes per network. Behind a proxy, set `TRUSTED_PROXIES`.
- **Page builder:** a refused message from a browser is answered with the page and status 422, not a redirect.
- **Page builder:** a synced section that already has the slug `site-header` or `site-footer` now shows on every published page, and one with a language suffix, such as `site-footer-fr`, on the pages in that language. A custom `public_template` gets them as `site_header` and `site_footer`.
- **Page builder:** scheduled dates are entered and shown in the editor's own time instead of UTC, and the editor and page list show what is scheduled.
- **Page builder:** `--published-only` exports the published copy of a page, without later unpublished edits.
- **Page builder:** new starter texts for the built-in blocks and presets. The default alt text of the Image block is now empty.
- **Page builder:** `/?locale=xx` for a language without a homepage redirects to the default language's instead of answering 404.

### Fixed

- **Generators:** `make:policy` uses "an" where the model's name needs it.
- **Testing:** the structure check accepts a function that has a class of the same name beside it.
- **Page builder:** editing a synced section no longer opens with its name, slug and description blank.
- **Page builder:** when the session ends, the editor asks you to sign in again and retry, and unsaved changes are kept in the browser and offered back after a reload.
- **Page builder:** a refused value (such as a number out of range) is shown on its block and field. The other blocks are still drawn, and a refused save says which block it is about.
- **Page builder:** the editor and its lists fit phones and tablets, and blocks can be focused and selected with the keyboard. Delete and Backspace remove a block only from the canvas.
- **Admin:** list tables line up with their headings, and pages have a side margin on phones. Cards on phones are shorter, because they leave out empty fields.
- **Errors:** 403, 419 and 429 error pages, including `errors/` views and the Inertia `Error` page, get a message in plain words. Expired and throttled pages have a "Try again" link, also in the `Error` page of new apps; `errors/` views get it as `retry_url`.
- **Metrics:** `karu_db_pool_overflow` is `0` for a pool that isn't full, instead of a negative number.
- **Database:** a foreign key violation, such as deleting a row that others refer to, answers 409 instead of 500, and like a duplicate value is no longer reported.
- **`karu new --jinja`:** pages have a side margin on phones, checkboxes and radio buttons have their normal size beside their label, and a form error is shown at its field, also to screen readers.
- **Admin:** `admin:grant` creates an account only for a yes answer (`y`, `yes`, `true` or `1`), no longer for other piped text or no input, and asks yes or no for required boolean fields such as `is_staff`, so it can create the first admin of such an app.
- **`karu new`:** React apps say so when a form or link can't reach the server, instead of doing nothing, and `flash.error` and `flash.status` have types from the start, so a page that reads them no longer breaks `types:check`.
- **Auth:** a `via()` guard answers `401` with `WWW-Authenticate: Bearer`, plus `error="invalid_token"` when nobody accepted the token that was sent.
- **OpenAPI:** query parameters keep the defaults of their model, and the query parameter that a handler gives to `cursor_paginate(cursor=...)` is listed.
- **Rate limits:** with two `Throttle`s around each other, the `X-RateLimit-*` headers of a successful response show the inner limit, as those of an error already did.
- **Testing:** `acting_as()` takes any object with an `id`, as `auth.id()` does, and not only one with `auth_id()`.
- **Validation:** a blank form field with a default, such as `slug: str = ""` or `count: int = 1`, is no longer refused as required. It gets its default. This also fixes creating a page in the page builder with only a title. A password and its confirmation that are both left blank count as matching.
- **Validation:** `validate()` called with its arguments the wrong way round raises a `TypeError` that says so.
- **Login:** a visitor who sends an Inertia form after their login ended sees "Please log in to continue." on the login page, and returns to the page with the form after logging in. Before, the login page appeared without a word. `Authenticate` puts the message in the flashed `error`. A template form gets it too while its session still exists; without one it gets the page for expired forms, whose link leads through the login back to the form.
- **Auth:** the error for a user model that lacks a method no longer repeats the word "User".
- **Tracing:** a queued job now continues the trace of the code that dispatched it, instead of starting a new one, and forwards its `traceparent` on outbound requests. The `queue.dispatch` and `queue.process` spans have the job's ID in `messaging.message.id`.
- **Queue:** `queue:show` and `queue:failed` redact secrets as the log does, and a queued mail that can't be read isn't quoted in the log.
- **Several workers:** an app that names no `BROADCAST_DRIVER` and registers no channel now starts with several workers, such as a new `--api` app. A broadcast or a web socket then raises until you name a driver. Before, every worker failed to start and Uvicorn kept restarting them.
- **Server:** a request cut off at shutdown answers 503, and the server's listening lines are JSON when the logs are JSON.
- **Routing:** a conflicting-routes error names both routes' handlers and names.
- **Scaffold:** `make:package` writes a package that depends on `karu[db]` and has a `.gitignore`, and a new app's `.env` says to set the PostgreSQL user and password.
- **Docs:** the `validation-and-auth` agent skill no longer names `Throttle.per_minute()`, which doesn't exist, and the AI guide's `useChat` example shows the message of a refused request instead of its JSON.
- **Page builder:** a page written left to right was shown right to left to a visitor with a right-to-left language.
- **Page builder:** the title of a card in a dark section is readable in light mode, forms have a margin on phones, and their fields and messages are easy to see.
- **Page builder:** a refused contact form no longer clears what was typed.

## [0.0.4] - 2026-12-25

`karu` and `karu-admin` were published as 0.0.4. `karu-pages` was not, because its code did not change.

### Added

- **AI:** added SQLAlchemy `orm.Model` classes `AIConversation` and `AIMessage` (lazily exported from `karu.ai`) mapped to `ai_conversations` and `ai_messages` for ORM queries and `karu-admin` resources.
- **Validation:** added the built-in `Email` validation rule (`karu.validation.Email`, backed by `karu.mail.Address`, with `allow_local=False` by default and no extra dependencies).

### Fixed

- **Admin:** `admin:members` now formats membership timestamps with `display.text_of()` instead of raw microsecond ISO strings.
- **CLI:** `default_commands()` now registers `ai:prune` only when `pydantic_ai` (`karu[ai]`) is installed, matching the optional-extra gating of `sqlalchemy` commands.
- **Localization:** `i18n:extract` no longer reports untranslated counts as needing translation for English source locales, matching `i18n:check`.
- **Testing:** `MailFake.assert_sent_times()` and `assert_queued_times()` now reject `bool` and non-`int` counts in the 2-argument `(cls, count)` form, and `contract_app_structure()` rejects generator functions in `app/listeners/`.
- **Tracing:** re-exported `TelemetrySpan` alongside `TelemetryTracer` from `karu.tracing`.
- **Admin:** excluded all `karu-admin` routes from OpenAPI schemas, kept unmatched paths under the panel's prefix inside its own middleware and `admin::errors/4xx` views instead of falling through to the host app's fallback, scoped `url.intended` on `/admin/login` to paths inside the panel, and hardened `admin:grant` and the record form builder against custom `sa.TypeDecorator` columns without `python_type`, `length`, `precision`, `scale`, or `timezone`.
- **Auth:** `ModelUsers[U: Authenticatable]` now bounds its generic type to `Authenticatable` and validates that the model class implements all `Authenticatable` methods immediately at construction time rather than failing on the first login request.
- **Database / Testing:** `karu.background()`, `request.background()`, and `karu.task` helpers (`task.both()`, `task.map()`, `task.run()`, `task.first()`, `task.timeout()`) now preserve an active `RefreshDatabase` test transaction (serializing safely via `TransactionScope.turn()`) while still clearing any caller application transaction, preventing SQLite `:memory:` pool deadlocks and invisible uncommitted rows on PostgreSQL.
- **Docs:** corrected bundled guides and skills for `str | MISSING | None`, `Hidden` vs `SecretStr`/`Encrypted` JSON behavior, `LogHandler` vs `log_extra_processors`, `ai.messages()` return type, `CommandTester` prompt helpers, `fake_image`, `WorkflowFake`/`WorkflowEvent`, `Head()` fluent builder and `guard_text`, and optional SSR session auth via `via(...).optional()`.
- **Generators:** `make:handler` prints clean PascalCase `make:test` hints for snake_case names, and `make:model` marks string/text password columns with `info=orm.HIDDEN` and uses `fake.email()` for `*_email` fields in generated factories.
- **OpenAPI:** the internal `/vendor/{ns}/{path:path}` asset route registered for packages with vendor assets is now excluded from generated OpenAPI schemas.
- **Options:** widened `Options.views_path`, `Options.public_path`, and `Options.locales_path` to `str | Path | None` and `Options.log_extra_processors` to `Sequence[Any]`.
- **Scaffold:** `resources/js/ssr.tsx` now passes `<PageProps>` to `createInertiaApp` so adding `sharedPageProps` in `resources/js/global.d.ts` passes `tsc --noEmit`; generated apps ignore Ruff `S105`/`S106` under `app/database/factories/`, widen `LISTENERS` in `app/listeners/__init__.py` to include `ListenerRegistration` and 3-tuples, and `make:package` sets `asyncio_default_fixture_loop_scope = "function"` under `[tool.pytest.ini_options]`.
- **Testing:** `TestClient.acting_as(user)` now applies to `client.websocket(...)` handshakes, so `authenticate_websocket()`, `auth.user()`, private/presence channel authorizers, and `broadcast.disconnect_user(user)` all recognize the acting user.
- **Testing:** `contract_app_structure()` now accepts synchronous (`def`) event listeners in `app/listeners/` alongside `async def` listeners, matching `karu.event`.
- **Testing:** `TestClient.inertia()` now accepts `component` either positionally (`client.inertia("Page", only=[...])`) or by keyword.
- **Testing:** `MailFake.assert_sent_times()` now accepts either `(count)` or `(mailable_cls, count)`, matching `assert_queued_times()`.
- **Tracing:** re-exported `TelemetryTracer` from `karu.tracing`.
- **Web:** `karu.web.back()` now accepts `*, status: int = 302` to match `redirect()` and `redirect_route()`.

## [0.0.3] - 2026-12-25

### Framework

- **Branding and theming (`karu.brand`):** added `Brand`, `ColorPair`, `ThemeTokens`, `Options(brand=...)`, `ThemePreference`, and a content-hashed, CSP-safe `/_karu/theme.css` stylesheet emitting semantic `--karu-*` CSS custom properties (`light-dark()`). `karu.view` exposes `brand`, `theme_stylesheet()`, and `theme_mode()`, `karu.head` inherits brand favicons and `theme-color` metadata, built-in fallback error pages pick up the app's brand, and `starter` / `karu new` scaffolds wire `--karu-*` into Tailwind v4 `@theme inline` and mobile-first `--ssr` CSS.

### Admin panel

- **Mobile-first layout and branding:** `karu-admin` now inherits `Options(brand=...)` (or takes its own `AdminPackage(brand=...)` override) and ships a mobile-first, zero-script redesign with a native HTML Popover drawer, responsive table-to-card lists on small screens, `>= 16px` inputs, and `44px` touch targets under the same strict CSP.

### Page builder

- Added the `karu-pages` package: a zero-build drag-and-drop visual page builder and CMS at `/builder` with 18 built-in components (including interactive maps, rich text, video embeds, CSRF-protected forms, and synced sections), cross-package extensibility via `extend(r)`, on-demand client-side hydration, dev-to-prod JSON bundle export/import with automatic snapshots and batch rollback, staged drafts with optimistic locking, scheduled publishing, media library uploads, loop-safe redirects, multi-locale pages, XML sitemap, and public page caching with ETags. See its [README](https://github.com/antosubash/karu/blob/v0.0.3/packages/karu-pages/README.md).

### Documentation

- Expanded the bundled framework guides (getting started, CLI and reference, realtime, workflows, deployment and observability) and updated the starter agent skills for auth, monitoring, and package standards.

### Fixed

- **Config:** startup checks for misspelled settings now require an exact match on short first words (such as `AI`, `DB`, `S3`, `APP`, `LOG`, `WEB`), so unrelated environment variables like `API_TIMEOUT_MS` no longer warn about `AI_TIMEOUT`.
- **Errors:** when multiple packages or a package and the app register `Errors(report=...)` or `Errors(render=...)`, `merge_errors()` now calls every `report` hook (each isolated) and tries `render` hooks starting with the app's and then the packages' until one returns a `Response`.
- **Queue:** `queue:failed` and `FailedJob.error` now summarize `ExceptionGroup` / `TaskGroup` failures (with or without a traceback) and exceptions whose messages embed chained tracebacks by the outer raised error.
- **View & Database:** registering a template namespace now clears Jinja2's compiled template cache, template path caching tracks `env.auto_reload`, and idle DB connection pre-ping accepts an injectable clock.
- **Workflows:** `ctx.child()`, `ctx.uuid()`, `ctx.now()`, `ctx.claim_token()`, `ctx.resume_url()`, and `ctx.inbox().drain()` now require an explicit `key=` when called in a side-by-side task (such as `asyncio.gather()`), preventing replayed runs from swapping saved results; `workflow:retry` also keeps already-handled failures untouched when code changes add a new failing step before them, and undoes earlier unhandled failures beside a refused `ctx.parallel()` in a single retry.
- **Inertia:** with `InertiaMiddleware(render_errors=True)`, an Inertia form submission whose CSRF token expired (`419`) now redirects `303` back to the form with a refreshed `XSRF-TOKEN` cookie, `errors._csrf` (keeping typed input), and `flash.error`, displayed by the default `FlashBanner` layout in `starter` and `karu new`.
- **HTTP Client:** fluent clones of `httpclient.Client` that keep the same transport now reuse one shared `httpx2.AsyncClient` with per-request timeouts and redirect settings (and without cross-request cookie persistence), while `with_transport()` gets its own pool like `public_only()`.

## [0.0.1] - 2026-12-25

The first release of **Karu** in its new numbering: a full-stack, async-first web framework for Python 3.12+, with an optional admin panel. It is experimental. APIs can change without notice, and it is not meant for production use.

Earlier releases, up to 0.2.2, were removed. An app that requires one of them, such as `karu>=0.2.2`, has to lower that to `>=0.0.1` and run `uv lock` again.

### Framework

- **HTTP:** routing, middleware with security headers, signed URLs, cookies, server-sent events, WebSockets, health and readiness probes, shareable pages that caches can keep, and OpenAPI 3.1 documents made from your routes.
- **Data:** a query builder, forward-only migrations and SQLAlchemy models for SQLite and PostgreSQL, with soft deletes, hidden and encrypted columns, exact decimals, factories, seeders, pagination and search.
- **Security:** Pydantic v2 validation, sessions, login, email verification, password reset, social login, authorization, rate limiting, hashing and encryption. Log lines, error pages and traces redact secrets.
- **Frontend:** Inertia v3 with React, Vite and Tailwind, live props, server-side rendering, and Jinja2 templates.
- **Background work:** queues, events, scheduling and durable workflows.
- **Communication:** mail, notifications and broadcasting over Karu's own WebSocket server.
- **AI:** Pydantic AI agents, streamed chat and saved conversations.
- **More:** cache, file storage, feature flags, localization with gettext, an HTTP client, logs, metrics and tracing.

### Tools

- `karu new` creates a full-stack, API or server-rendered app, for SQLite or PostgreSQL, with agent skills and checks for the shape of its modules.
- `make:*` generators write code that is wired and typed, and `make:package` starts a reusable package.
- A test client, fakes for the subsystems and contract tests for your own drivers.
- Startup checks report all wrong settings at once, and `serve` and the workers take `--reload`.
- The guides ship inside the package, so they match the installed version.

### Admin panel

- The new package `karu-admin` adds a panel at `/admin` with its own sign-in for the app's users. Admins look through the app's models and add, change, delete and restore records. Those who run the app see what needs attention, act on failed jobs, scheduled tasks, caches, workflows and feature flags, and see who changed what. See its [README](https://github.com/antosubash/karu/blob/v0.0.1/packages/karu-admin/README.md).

[0.0.13]: https://github.com/antosubash/karu/compare/v0.0.12...v0.0.13
[0.0.12]: https://github.com/antosubash/karu/compare/v0.0.11...v0.0.12
[0.0.11]: https://github.com/antosubash/karu/compare/v0.0.10...v0.0.11
[0.0.10]: https://github.com/antosubash/karu/compare/v0.0.9...v0.0.10
[0.0.9]: https://github.com/antosubash/karu/compare/v0.0.8...v0.0.9
[0.0.8]: https://github.com/antosubash/karu/compare/v0.0.7...v0.0.8
[0.0.7]: https://github.com/antosubash/karu/compare/v0.0.6...v0.0.7
[0.0.6]: https://github.com/antosubash/karu/compare/v0.0.5...v0.0.6
[0.0.5]: https://github.com/antosubash/karu/compare/v0.0.4...v0.0.5
[0.0.4]: https://github.com/antosubash/karu/compare/v0.0.3...v0.0.4
[0.0.3]: https://github.com/antosubash/karu/compare/v0.0.1...v0.0.3
[0.0.1]: https://github.com/antosubash/karu/releases/tag/v0.0.1
