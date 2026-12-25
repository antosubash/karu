# Changelog

All notable changes to **Karu** are documented in this file. That includes the `karu-admin` and `karu-pages` packages, which share the same version.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **Admin:** first-run setup wizard at `/admin/setup` and `admin:setup` CLI command. While no admin exists (with the default `is_member` access rule), `/admin` leads to `/admin/setup` to check readiness (`karu migrate`) and guide setup. `admin:setup` prints a 30-minute one-time signed link that creates the first admin account (or signs in with an existing account), records setup completion in `admin_setup` (`admin_0004_create_setup`), signs the admin in, and permanently closes `/admin/setup` (`404`). `admin:grant` also closes setup.
- **Brand:** new `ThemeTokens` colors `on_danger`, `success`, `success_surface`, `warning`, `warning_surface`, `field_border` and `accent_surface`, and the calculated CSS properties `--karu-accent-hover` and `--karu-focus`. In debug mode, `serve` warns (`brand.low_contrast`) about hex brand colors that are too hard to read, and `karu.brand.contrast_problems()` and `contrast_ratio()` check them in your tests.
- **Metrics:** `queue:work --metrics-port=9100` serves the worker's own metrics, so that Prometheus sees the `processed` and `failed` counts of `karu_queue_jobs_total`. The new gauge `karu_queue_failed_jobs` reports the stored failed jobs of each queue connection that several processes share, also in the web server's `/metrics`. A gauge is left out while its store doesn't answer, instead of repeating the last number.

### Changed

- **Page builder:** synced sections are edited in the visual editor instead of as JSON. The builder's `POST /synced-blocks/{id}/update` form route is now `PUT /synced-blocks/{id}` with a JSON body.
- **Errors:** an expired form now says "This page expired. Please try again." instead of "CSRF token mismatch.", in JSON answers too. The `X-CSRF-Error` header and the status (419) are the same.
- **Brand:** the default theme has a new look: a blue-green accent on cool grays, with slightly rounder corners. **Apps that don't set these tokens change color when they upgrade.** To keep the old look, pass `ThemeTokens(bg=ColorPair("#f8fafc", "#0f1419"), surface=ColorPair("#ffffff", "#171d24"), surface_subtle=ColorPair("#f1f5f9", "#1e2630"), border=ColorPair("#dce3ec", "#2b3544"), ink=ColorPair("#0f172a", "#eef2f7"), ink_muted=ColorPair("#4b586c", "#98a6b8"), accent=ColorPair("#1d4ed8", "#60a5fa"), on_accent=ColorPair("#ffffff", "#09111f"), danger=ColorPair("#be123c", "#fb7185"), danger_surface=ColorPair("#fff1f2", "#3b1320"), radius="0.5rem")` to your `Brand(tokens=...)`.
- **`karu new --ssr`:** new apps have a page header with the brand's logo or name, and styles for forms, cards, messages and buttons. The defaults use `:where()`, so any class of your own overrides them.
- **Admin:** by default only an operator (`can_operate`) may now change, delete or restore someone else's account if it can use the panel, and only an operator may give an account access to it. Before, anyone who could edit users could take over such an account.
- **`karu new`:** new React apps style plain forms, buttons, links and messages that have no `class`, so pages from the "Build Login" guide are ready to use. `app.css` has utilities for the new brand colors, and the welcome page is simpler. The guide now shows each error at its field, also to screen readers.
- **Admin:** the panel uses the new brand colors for field borders, hover, the current menu item, messages and delete buttons.
- **Packages:** every release now publishes `karu`, `karu-admin` and `karu-pages` under one version, and `karu-admin` and `karu-pages` require exactly that version of `karu`. Upgrade them together, such as with `uv lock --upgrade-package karu --upgrade-package karu-admin`.
- **`karu new`:** React and `--ssr` apps answer `/ready`, which checks the database, as `--api` apps do. Their `.env` names the SQLite database for it.

### Fixed

- **Page builder:** editing a synced section no longer opens with its name, slug and description blank.
- **Page builder:** when the session ends, the editor asks you to sign in again and retry, and unsaved changes are kept in the browser and offered back after a reload.
- **Page builder:** a refused value (such as a number out of range) is shown on its block and field. The other blocks are still drawn, and a refused save says which block it is about.
- **Page builder:** the editor and its lists fit phones and tablets, and blocks can be focused and selected with the keyboard. Delete and Backspace remove a block only from the canvas.
- **Admin:** list tables line up with their headings, and pages have a side margin on phones. Cards on phones are shorter, because they leave out empty fields.
- **Errors:** 403, 419 and 429 error pages, including `errors/` views and the Inertia `Error` page, get a message in plain words. Expired and throttled pages have a "Try again" link, also in the `Error` page of new apps; `errors/` views get it as `retry_url`.
- **Metrics:** `karu_db_pool_overflow` is `0` for a pool that isn't full, instead of a negative number.
- **Database:** a foreign key violation, such as deleting a row that others refer to, answers 409 instead of 500, and like a duplicate value is no longer reported.
- **`karu new --ssr`:** pages have a side margin on phones, checkboxes and radio buttons have their normal size beside their label, and a form error is shown at its field, also to screen readers.
- **Admin:** `admin:grant` creates an account only for a yes answer (`y`, `yes`, `true` or `1`), no longer for other piped text or no input, and asks yes or no for required boolean fields such as `is_staff`, so it can create the first admin of such an app.
- **`karu new`:** React apps say so when a form or link can't reach the server, instead of doing nothing, and `flash.error` and `flash.status` have types from the start, so following the "Build Login" guide no longer breaks `types:check`.
- **Auth:** a `via()` guard answers `401` with `WWW-Authenticate: Bearer`, plus `error="invalid_token"` when nobody accepted the token that was sent.
- **OpenAPI:** query parameters keep the defaults of their model, and the query parameter that a handler gives to `cursor_paginate(cursor=...)` is listed.
- **Rate limits:** with two `Throttle`s around each other, the `X-RateLimit-*` headers of a successful response show the inner limit, as those of an error already did.
- **Testing:** `acting_as()` takes any object with an `id`, as `auth.id()` does, and not only one with `auth_id()`.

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

[0.0.4]: https://github.com/antosubash/karu/compare/v0.0.3...v0.0.4
[0.0.3]: https://github.com/antosubash/karu/compare/v0.0.1...v0.0.3
[0.0.1]: https://github.com/antosubash/karu/releases/tag/v0.0.1
