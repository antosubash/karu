# Changelog

All notable changes to **Karu** are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **Localization (`karu.i18n`):** Translate an app with gettext `.po` files (`Options(locales_path=...)` and the `karu[i18n]` extra, which installs Babel). `SetLocale` picks the language from the user's `preferred_locale`, the session, or the browser. Python code, Jinja templates, React pages (`useI18n`), validation and error messages, notifications, auth emails and queued jobs all follow it. `i18n:extract` collects the text, `i18n:check` and `assert_translations_complete()` find what is missing, and packages can bring their own translations. The starter app is in English and Spanish.
- **AI agents (`karu.ai`, optional extra `karu[ai]`):** Pydantic AI agents get the app's model (`AI_MODEL`, `Options(ai_model=...)`), its API keys from `.env`, and its tracer through the `ai.Karu()` capability. `ai.chat()` streams answers in the Vercel AI SDK's format and saves the conversation, also when the client leaves halfway. Conversations are kept in SQLite or PostgreSQL (`ai.conversations_migration()`, `ai:prune`) and belong to one user. Tests use `client.fake_ai()` and `contract_conversation_store`. The starter app has a chat page.

### Changed

- Karu's own validation rules use the names from a model's `labels()`, as Pydantic's messages already did.
- The app doesn't start when `APP_LOCALE` is not a language name such as `es` or `pt_BR`.

## [0.2.0] - 2026-12-24

Feature-complete `v0.2.0` release of **Karu** adding scoped feature flags, multi-channel notifications, full-text and vector search, realtime live Inertia props, durable replayable workflows with v2 primitives, OpenAPI AST introspection, expanded CLI generators & `docs:search`, full `.env`/`Config` wiring, Playwright browser E2E, and CI/release hardening.

### Added

- **Scoped Feature Flags (`karu.feature`):** Per-`App` `FeatureManager` with `UnitScope`-isolated memoization, `MemoryFeatureStore`, `DatabaseFeatureStore` (`features_migration()`), `feature.for_everyone()` to activate, deactivate or forget a flag for every stored scope, `RequireFeature` route middleware, `feature:purge` CLI command, `FeatureFake`, and `contract_feature_store`.
- **Notifications (`karu.notification`):** Multi-channel `NotificationManager` (`mail`, `database` with `notifications_migration()`, `broadcast`, `ShouldQueue`), custom channels, `NotificationFake`, and `contract_notification_channel`.
- **Full-Text & Vector Search (`karu.search`, `karu.db`):** `SearchManager` with 4 engines (`Null`, `Memory`, `Database` with `search_documents_migration()`, `PgVector` with `pgvector_documents_migration()`), model lifecycle auto-sync, `without_syncing_to_search()`, `search:import` / `search:flush` / `search:status` CLI commands, `SearchFake`, `contract_search_engine`, and `Query.where_full_text()` / `Query.order_by_vector_distance()`.
- **Realtime Live Inertia Props (`karu.inertia`):** `karu.inertia.live()` (`LiveProp`) and `broadcast_live()` over Reverb, the starter's `karuLive.ts`, which connects Inertia's own live props to Reverb at `/ws`, and `AssertableInertia.has_live()`.
- **Durable Workflows (`karu.workflow`):** Deterministic replayable `karu.workflow` (`Workflow`, `WorkflowContext`, `WorkflowManager`, `MemoryWorkflowStore` / `DatabaseWorkflowStore` with `workflows_migration()`, persistent per-run `WorkflowRun.queue`, `workflow.run` / `workflow.step` tracing spans, `workflow:list` / `workflow:inspect` / `workflow:cancel` / `workflow:retry` CLI, `WorkflowFake`, `contract_workflow_store`).
- **Workflow v2 Primitives (`karu.workflow`):** Per-step `tries`/`backoff`/`timeout` and `ctx.fatal()` (`FatalStepError`), deterministic `ctx.parallel()`, typed `Inbox[T]` (`receive()`/`drain()`), HMAC-signed `ctx.claim_token()` / `verify_claim_token()` / `resume_with_token()`, and `RunSummary` / `RunFilter` / `WorkflowManager.runs()`.
- **Workflow operations (`karu.workflow`):** `ctx.resume_url()` and `resume_routes()` for signed links that resume a run (`GET` asks for confirmation, only `POST` resumes), the events `RunCompleted`, `RunFailed` and `RunCancelled`, `workflow:recover` to queue runs again that lost their queue job, and `workflow:prune` to delete old finished runs. A custom `WorkflowStore` needs the new `list_stranded` and `prune_runs`.
- **Debounced jobs (`karu.queue`):** `@job(debounce_for=..., max_wait=...)` with an optional `debounce_id()` runs only the latest of several dispatches. The state is kept in the cache, so shared queues need a shared cache store.
- **OpenAPI AST Introspection & CLI Generators (`karu.openapi`, `karu.scaffold`, `karu.docs`):** Automatic OpenAPI introspection for in-body `r.validate()` / `r.validate_query()` calls and route/stack middleware (`Authenticate`, `Throttle`, `HandlePrecognition`); `make:notification`, `make:workflow`, `make:mail`, and `make:policy` generators; and standalone/app `docs:search` (`karu.docs.search_docs()`).
- **Config Wiring, Middleware & Helpers:** Full `.env`/`Config` wiring (`FeaturesConfig`, `SearchConfig`, `WorkflowConfig`, `MetricsEnvConfig` with `METRICS_*` & `SecretStr` auth token, `OpenAPIEnvConfig` with `OPENAPI_*`, `S3_FORCE_PATH_STYLE`, `LOG_FORMAT`, `LOG_ACCESS_LEVEL`, `TRACING_SAMPLE_RATIO`, `TRACING_HEADERS`, `TRACING_IGNORE_INCOMING_HEADERS`) and `Callable[[App], ...]` store/engine factories on `Options`; `PreventStaleDatabaseReads`, `MiddlewareStacks.reverb`, and `karu.str.plural()` / `karu.str.singular()`.
- **Contract Coverage & Playwright Browser E2E:** Expanded driver contract suites (`FailoverStore`, `PgVectorSearchEngine`), Playwright browser E2E suite (`tests/e2e/`) with a CI `e2e` job, and expanded utility module unit tests.

### Changed & Hardened

- **Workflows survive dead workers:** A worker now leases the run it is working on (`lease_token` / `leased_until` on `workflow_runs`), so a run whose worker died continues when the queue redelivers its job, and `workflow:retry` accepts any run that hasn't completed and that no live worker holds. A worker that dies can no longer lose a signal it was reading or start a child workflow twice. Using a step name or an explicit `key=` twice in one run fails the run instead of silently replaying the first result. `WORKFLOW_STORE` defaults to `database` (add `workflows_migration()`), and to `memory` in tests.
- **Search index no longer receives hidden or encrypted columns:** `search:import` indexed raw database rows, so `model.hidden()` columns such as password hashes reached the search engine. It now hydrates models (skipping soft-deleted rows, and using the model's own table) and indexes `to_searchable_array()`. Automatic sync, `search.index()` and `search:import` all drop a model's own `hidden()` and `encrypted()` fields from its document. If you indexed models with a pre-release build, run `search:flush` and then `search:import`.
- **Search fixes (`karu.search`):**
  - Documents are stored under `search_key()`. Before, a different `id` in the document won, and deleted records stayed in the index.
  - A search engine that fails no longer fails the model write or skips other after-commit callbacks. The error is reported.
  - Queued syncs read the row again, so a late or retried job can't bring back a deleted record or an old version.
  - `without_syncing_to_search()` applies to the current task instead of the whole request, so overlapping blocks can't leave syncing switched off.
  - The database engine returns the best match first and fills in `score`. It and the pgvector engine filter, sort and count facets in SQL instead of loading the whole index.
  - `Decimal`, `UUID` and `datetime` filters match on every engine, and `Decimal` fields sort as numbers.
  - The migrations create a full-text index on PostgreSQL, and the pgvector one enables the `vector` extension.
  - pgvector queries with both text and a vector now match the text too, and pages no longer overlap when documents are equally close.
  - `search:import` reads tables in batches, and `search:status` checks the engine's table.
  - Startup refuses two models with the same index name, and a `searchable_as()` that isn't a classmethod.
  - If you created the search tables with a pre-release build, drop them, delete their rows from the `migrations` table, and then run `migrate` and `search:import`.
- **Social login errors:** An unreachable provider, a response that is not JSON, and a login the person cancelled (`error=access_denied`) now raise `OAuthError` (400) with a clear message instead of a server error or a misleading one. A provider response without a user id is refused; before, it gave an empty id (or `"None"` for GitHub), which could match the wrong account.
- **Runtime fixes & modularity:** `App.close()` cleans up all cache stores, and `karu.search` engines were split into focused modules with SQL pagination pushdown.
- **App layout:** `karu new` and the starter app now use `app/routes/{web,api,channels}.py`, `app/database/{migrations,seeders,factories}/`, `app/commands/`, `app/jobs/`, `app/events/`, `app/listeners/`, `app/services.py` and `tests/feature/`, and the full-stack template ships `AGENTS.md`. The `make:*` commands write to these folders, and `make:command`, `make:job` and `make:seeder` now register what they create. They refuse names that would stop the app from starting (Python keywords, or a command or seeder name already in use). Existing apps that keep `app/migrations/` directly under `app/` keep generating there.
- **`cache.flexible()` survives a cancelled caller:** When several callers waited for the same value and the one computing it was cancelled, the others failed with `CancelledError`. Now one of them computes it.
- **Startup, logging and console fixes:** When startup fails, the shutdown hooks that a package registered after its startup hooks are skipped if those never ran. Records sent through Python's `logging` reach the app logger in `main.py` commands and ASGI servers. Console options that take a value according to the command's `usage` accept `--times 3` as well as `--times=3` in `c.options`; list them in `value_options` when `usage` doesn't show it.
- **Database fixes (`karu.db`, `karu.schema`):**
  - SQLite schema changes no longer lose data: adding a column with a default inside a migration deleted the rows that reference the table, and a rebuild dropped expression indexes, triggers and unnamed checks. Foreign key columns can be added to an existing table, indexed columns can be dropped (not while a view or trigger uses them), foreign keys on columns are named `fk_<table>_<column>` (`drop_foreign()` finds older ones by that name too), and `t.primary()` works in `alter()`. Migrations can change tables that others reference: they run with foreign keys off, check them before the commit, and so don't cascade deletes. `schema.transaction()` does the same in your own code.
  - `count()` and the other aggregates are right for distinct, grouped and union queries, and unions are ordered and limited as a whole. `where_raw()` fragments get parentheses and can use the same parameter names, `order_by()` and `having()` accept raw expressions and aliases (an alias comes before a table column with the same name; write `table.column` for that), and `db.table(...).chunk()` respects `limit()`.
  - On PostgreSQL, `where()` and `where_in()` match uuid, date, datetime and bytes columns, and strings against numbers. Write results report the real row count. `insert_many()` and `upsert()` send large batches in parts, so `ExecResult.lastrowid` is `None` after several rows; use `returning=`.
  - `db.transaction()` on SQLite takes the write lock at the start, so concurrent transactions wait instead of failing, and datetimes with a time zone are stored in UTC. Rows saved earlier with another offset keep it and no longer match, so rewrite those columns in UTC. Raw SQL accepts datetimes and `Decimal` as parameters there.
  - Every after-commit callback runs even when one fails.
  - `schema:dump` covers views, triggers and expression indexes on SQLite, and vector columns on PostgreSQL. PostgreSQL dumps made by `0.1.0` wrote `%` as `%%`; run `schema:dump` again if yours contains one.
  - Reads and bulk inserts through `db.table(...)` do less work per query and per row.
  - `without_foreign_key_constraints()` runs its block in one transaction, as it already did on PostgreSQL. The database extras need `alembic>=1.18.2` and `sqlalchemy>=2.0.28`.
- **Breaking: `db.use_write_pdo()` is now `db.use_writer()`**, and the column modifier `unsigned()`, which did nothing, is gone. So is the unused `lock=` argument of `Migrator()`; pass it to `run()` or `fresh()`.
- **Breaking: guessed table names use real plurals:** `t.foreign_id("status_id").constrained()` references `statuses`, and `person_id` references `people`. Factories for tables guess in the same way, so `media` gives `medium_id`. Pass the table name, or `foreign_key=`, if yours differs.
- **Breaking: bulk writes refuse what they can't apply:** `update()`, `delete()`, `increment()` and `decrement()` raise `ValueError` when the query has `limit()`, `offset()`, `group_by()`, `having()`, `distinct()` or a filter on another table. They used to ignore it and change every matching row.
- **Inertia pages:**
  - Head tags set with `head=Head(...)` now change on each visit to another URL, not only on the first page load. **Breaking:** add `serverHead: true` to `createInertiaApp` in `resources/js/app.tsx`, or Inertia's client removes these tags when the page starts. Print them in the root view with `{{ inertia_head }}`. The prop name `head` is now reserved.
  - `InertiaMiddleware(render_errors=True)` reports server errors, and runs the app's own `Errors(render=...)` before it falls back to the `Error` page. Before, a `500` or `503` shown on that page was never reported.
  - Page URLs stay percent-encoded, so paths with spaces or non-ASCII letters no longer cause wrong history entries or reload loops. `inertia.location()` accepts them too.
  - A flash value set and shown in the same request no longer appears again on the next page.
  - `inertia.scroll()` also takes `Paginator` and `SimplePaginator`. A value without pages now raises `TypeError` instead of sending scroll data that never loads more.
  - Partial reloads with a dotted path in `only` or `except`, such as `only: ["auth.notes"]`, or with just `except`, load the right props.
  - `preserve_big_integers` covers integers inside models, dataclasses, paginators and sets.
- **Hidden model fields in JSON:** `model.hidden()` fields, such as password hashes, were written when the models were in a generator, `map()`, set or deque instead of a list. They are now left out there too.
- **Package assets:** Files copied with `vendor:publish` now replace the package's own, and follow `VIEWS_PATH` and `PUBLIC_PATH`. Asset URLs without the current content hash are no longer cached for a year.
- **`karu new --ssr`:** The generated app and its tests find `public/` and the views when they are started from another folder.
- **`TestClient` and `live_server()`** look for views, `public/` and other files under `Options(base_path=...)`, so tests can run from any folder.
- **`vite build` on a running server:** Pages keep using the last good manifest while a build replaces it, instead of failing.
- **`Head.render()`** no longer takes `skip_title`. `Head.tags()` returns the elements one by one.
- **Several server workers:** New apps have a `create_app()` factory in `app/bootstrap.py` for `uvicorn app.bootstrap:create_app --factory`.
- **Typed `@job`:** A decorated class keeps its type, and a decorated function is typed as a factory for its job.
- **Mail fixes:** An address must be exactly one valid mailbox, so `"a,b@example.com"` or `"Bob <bob@example.com>"` as an `Address` is refused. Messages carry `Date` and `Message-ID`. `MAIL_USE_TLS=true` works without also turning STARTTLS off. Inline images work in HTML-only mail that also has attachments, attachments keep their `charset`, and a named recipient on an international domain no longer fails.
- **Notification fixes:** A retried `database` notification is stored once, and a queued notification with one unsupported channel no longer queues the others first.
- **Live update fixes:** A socket dropped while its subscription was being authorized no longer stays in the presence roster. A binary frame (closed with `1003`) or a malformed auth token (refused) no longer causes a server error. A replay longer than `BROADCAST_OUTBOX_SIZE` no longer disconnects the client. Members who join while the roster is read are announced after it. `reverb:start` no longer reports ordinary disconnects as errors, and warns when `BROADCAST_DRIVER` is `local`.
- **Broadcast history survives restarts correctly:** A channel's `seq` now starts at the current time in milliseconds instead of 1. After a restart or an expiry, a reconnecting client is told `resume_failed` instead of silently missing messages. `BROADCAST_HISTORY_TTL` also applies to the `local` driver, whose memory used to grow with every channel.
- **Routing and request fixes:**
  - *Security:* A client can no longer choose the app's host or scheme with its own `Forwarded` header behind a proxy that uses `X-Forwarded-*`, or by sending its own `X-Forwarded-Host`, `-Proto` or `-Port` through a proxy that appends to them. With several proxies, list them all in `TRUSTED_PROXIES`: `*` believes only the nearest one. A malformed port in `Host` no longer crashes the request. Responses that set cookies are always marked `private`, so a CDN can't hand out one visitor's session. Throttles with different limits no longer share a count.
  - *Limits and bodies:* A route's `limits()` can be higher than the global ones. A streamed response can read the request body without losing parts of it. A JSON request without a body counts as no input in `input()`, `all_input()` and `validate()`.
  - *Errors:* Errors inside a stream, or from sending a missing file, are reported. A `TimeoutError` from your own code is no longer reported as a `408`. An `Errors(render=...)` hook that raises falls back to the default response, and one that raises an `HttpError`, such as `abort(404)`, answers with that error. Errors from global middleware carry CORS headers. A stream notices that the client left even behind a large unread request body. Routes under the API prefix always answer errors in JSON unless they set `json_only(False)`.
  - *Routing:* `without()` also skips middleware from enclosing groups. Request paths keep leading and trailing spaces. `redirect()` and `created(location=...)` accept non-ASCII URLs. `CacheHeaders` leaves redirects and form posts alone unless its value forbids reuse. CORS origins match with or without the default port. An `SSEEvent` with only a comment no longer triggers `onmessage`.
- **Unsupported databases stop startup:** A `DB_URL` or `DB_READ_URLS` with an unknown scheme, such as `mysql://`, now fails at startup instead of at the first query.
- **Workers keep long jobs and survive outages (`karu.queue`):** A worker renews the reservation of a running job, so a job that takes longer than `QUEUE_RETRY_AFTER` no longer runs twice. A worker whose reservation has lapsed no longer settles the job's chain, batch or unique lock. A job that kills its workers fails after its `tries` instead of being started forever, and so does a stored job that can't be read. An unreachable queue no longer ends `queue:work`. With `--concurrency`, free slots take new jobs while a long one runs, and a sync job that hangs no longer blocks the ones after it. A job that raises `CancelledError` fails instead of stopping the worker. A job that a stopping worker interrupts is queued again at once and keeps its tries. `queue:clear` leaves jobs that are running alone.
- **Jobs get the arguments they declare:** Job arguments and queued events are converted back to their annotated types, including nested dataclasses, Pydantic models (with their aliases) and enums. A queued listener for a base class gets the subclass that was dispatched. A job or event is refused if it holds a Pydantic `SecretStr`, or has a database model with hidden columns inside a Pydantic model, because the worker would get a copy without those values. An event that is itself a database model is broadcast without its hidden columns.
- **Queue fixes:** `QUEUE_DEFAULT` and `QUEUE_TIMEOUT` now apply to every job that sets no `queue` or `timeout`, built-in ones included. `QUEUE_TIMEOUT`, `QUEUE_RETRY_AFTER` and a job's own `timeout` must be above zero. Two kinds of unique job may use the same ID. On the `sync` queue a failing chain step runs once, and `bulk` and batches run every job before raising the first error. `queue:retry` runs a job of a cancelled batch, and `queue:retry all` goes on past a job it can't retry, for example because its connection no longer exists. A chain that stops at a unique job that is already queued logs it and runs its catch callbacks. The database queue follows the order of `--queue=high,default`. `make:job` accepts `--force`. Redis no longer fails when thousands of delayed jobs come due at once. `EventFake` and `QueueFake` can be entered twice and used with `async with`.
- **Scheduler fixes:** A scheduled command no longer shuts down `schedule:work`. A slow task no longer makes the next minutes late or skipped, so use `without_overlapping()` for a task that must not overlap itself. An error in a filter, a lock or an event listener fails one task instead of the whole run. `when()` and `skip()` accept async functions, which used to count as true every time. Sync functions run in a thread, so a slow one doesn't hold up the others. The same function scheduled twice no longer shares one lock.
- **Process timeouts (`karu.process`):** `timeout()` and `idle_timeout()` also end a command whose background child keeps the output open, and an error in an output callback stops the process instead of leaving `run()` waiting.
- **Breaking: `QUEUE_DEFAULT` takes effect:** The setting was ignored before. If your app sets it, jobs that are already queued are still on `default`, and so are workflow runs in progress. Run `queue:work --queue=<name>,default` until they are done.
- **Breaking: queue and scheduler interfaces:** A custom queue driver's `ack()` and `release()` return whether the reservation was still held, and `fail()` returns an empty string if it wasn't; `runs_inline = True` replaces `supports_retry = False`; `retry_after` and `renew()` (`Renewer`) are optional. `ScheduledTask.is_due()` is async and `Schedule.due_tasks()` is gone. `execute_envelope()` no longer takes `executor`, `on_outcome`, `tracker` or `log_lifecycle`. A sync function in `Schedule.call()` runs in a thread without an event loop; make it `async def` if it calls asyncio or `background()`. Jobs without a queue have `queue = None` until they are dispatched.
- **Breaking: Python names for modules, routes and requests:** Change these when you upgrade from `0.1.0`:
  - `karu.str`, `karu.json` and `karu.date` are now `karu.strings`, `karu.jsonlib` and `karu.dates`, so they no longer hide Python's own names. The response builder `karu.web.json()` is now `json_response()`.
  - A wildcard route parameter is written `{path:path}` instead of `{path...}`. The old form stops startup with the new spelling.
  - `abortf()` is gone: use `abort(404, f"...")`.
  - Functions that take the request name it `request` instead of `r`, which matters where you pass it by keyword: `inertia.render(..., request=request)`.
- **Breaking: `StartupError` is an `ExceptionGroup`:** `except*` works on it and its traceback shows every collected error. It no longer accepts an empty list, and a subclass with its own arguments must override `__new__` instead of `__init__`. `errors` still works and is the same as `exceptions`.
- **Breaking: logins are tied to the user class and password:** A session or remember cookie is now signed together with the class of the user and the current password hash. A new password, a password reset and `logout_other_devices()` therefore end logins with every session driver, and a guard only accepts its own class of user. When you upgrade:
  - Everyone has to log in once more.
  - Setting `session.user_id` no longer logs a user in. Use `SessionGuard.login()`.
  - `SessionGuard.logout_other_devices()` returns nothing, and `SessionGuard(session_store=...)` and `Users.find_by_remember_token()` are gone.
  - `SessionStore.write()` takes `existing=` and returns whether it stored the session, so a request that ends after a logout can't bring the session back. Custom stores need the change; `contract_session_store` checks it.
  - `hash_reset_token()` takes the user's id as well, and reset links sent before the upgrade stop working.
  - `verify_email_request()` stores the verification through `Options.users`. For a user that lives in another provider, pass `users=`.
- **Breaking: signed links are tied to their domain:** A link to a route with a fixed domain other than that of `APP_URL` only works there, `expires` can't be listed in `ignore=`, and repeated query parameters must keep their order. Links to such routes that were signed before stop working.
- **Login and session fixes:** "Remember me" works on several devices and expires on the server. `logout()` no longer depends on `LoggedOut` listeners. Login, logout and `session.regenerate()` replace the CSRF token. `find_by_email()` finds an address as typed or in lower case. A damaged password hash is a failed login instead of an error. The default guard can change passwords outside a request. A cookie session that is too large drops the old form input before it fails. Saving a session no longer pins reads to the primary database, and the file store no longer blocks the event loop.
- **URL fixes:** `urls.to()` and `temporary_signed_url()` accept a path with a query and a fragment, links to routes with their own domain keep the port of `APP_URL`, and guests who asked for a page with non-ASCII characters in its path get back to it after login.
- **Storage fixes:**
  - A URL signed for one built-in disk no longer works on another. Before, a file uploaded through a URL of the private `local` disk could end up on `public`. Signed URLs made before the upgrade stop working. New `STORAGE_LOCAL_URL` and `STORAGE_PUBLIC_URL` set the path, and optionally the host, of each disk's URLs.
  - Files from private disks are sent with `Cache-Control: private, no-cache`, and text files with `charset=utf-8`. `a.csv.gz` is served as gzip instead of CSV.
  - A `Range` download reads the file once, so it can't mix two versions, and S3 is read in 4 MiB parts instead of 64 KiB ones.
  - `LocalDisk` lists files that a folder left empty used to hide, and reports a key below a file as missing. Very long names and numbers, and a disk without a key, give a 4xx response instead of a 500.
  - `S3Disk` never combines configured keys with an unrelated `AWS_SESSION_TOKEN` (new `S3_SESSION_TOKEN`), and `list("name")` no longer reads the whole bucket.
- **File inputs left empty count as missing:** A required `UploadedFile` now fails validation, and an optional one declared with `= None` is `None`. `FileRule` no longer reads the whole file to check its type.
- **Breaking: Custom storage disks:** `get_stream()` takes `start=` and `end=`, and a `verify_signed_request()` method must accept `url_prefix=`. `StorageFake` is now a `MemoryDisk` instead of a wrapper around one, and `client.fake_disk()` replaces the app's default disk instead of always `local`.
- **Breaking: smaller mail and live update API:** `karu.reverb.Reverb` is gone: use `ChannelHub`. `Mailer` takes `queue_resolver` instead of `queue_manager`. `Email.header()` refuses headers the message builds itself, such as `Subject` and `Bcc`. Queued mail with attachments uses a new payload format, so let the queue drain before you upgrade.
- **Breaking: Resend removed:** `ResendTransport`, `MAIL_MAILER=resend` and `RESEND_API_KEY` are gone, because Karu no longer ships integrations that need an outside service (see the scope in `docs/implementation-plan.md`). Use `smtp` with your provider's SMTP server, or register your own `Transport` with `Options(mailers=...)`.
- **Pydantic 2.11:** Karu now needs `pydantic>=2.11`.
- **Cache stores are safe under concurrent use:** `FileStore` no longer loses increments or gives one lock or `add()` to several processes. `DatabaseStore` on SQLite waits instead of failing with "database is locked". Redis `touch()`, `increment()` and `compare_and_swap()` keep empty lists and large integers exact. Reading an expired key no longer deletes a newer value, `pull()` gives a value to one caller, and `MemoryStore` drops expired entries as it is written.
- **Cache fixes:** Unreadable entries are a miss on every store, keys longer than 255 characters work on PostgreSQL, `remember()` uses the store's `default_ttl`, and `memo()` returns copies. `karu[redis]` needs `redis>=5.3`.
- **Feature flags:** A first check no longer overwrites an `activate()` that ran at the same time, and concurrent first checks agree.
- **Breaking: stricter cache and feature flag rules:**
  - `remember()`, `flexible()` and `feature.value()` return the JSON form from the first call on.
  - `FailoverStore` keeps locks on the primary unless you pass `failover_locks=True`.
  - `Options.cache_stores` must include a `"default"` store, a lock needs a positive, finite duration, and an open Redis connection must be removed before its URL changes.
  - A custom `FeatureStore` needs an `add()` method, and a cache store built on `BaseEnvelopeStore` needs `update_envelope()`. `put_envelope()` no longer takes a `ttl`, because the envelope has the expiry.
  - `when()` and `RequireFeature(on_inactive=...)` no longer fill callback parameters that have a default.
- **Leaner optional extras:** Dropped unused `mysql` and `websockets` optional extras (PostgreSQL and SQLite only).
- **CI & release hardening:** Added `otel` to dev extras, switched CI Postgres service to `pgvector/pgvector:pg17`, added `--cov=karu` coverage reporting in CI, expanded live Postgres/pgvector test coverage and optional-extra isolation tests, and expanded `release.yml` with bare-wheel smoke checks, `_starter_template` frontend checks, and a `pytest` verification gate.

## [0.1.0] - 2026-12-23

First `v0.1.0` milestone release of **Karu** with OpenAPI 3.1, per-`App` observability, readiness probes, standalone Reverb server, full driver contract suites, and security hardening.

### Added

- **OpenAPI 3.1 (`karu.openapi`):** Automatic route/schema introspection from inline typed path params, Pydantic inputs, and `.openapi(...)` metadata; built-in `/openapi.json` plus optional Swagger UI / Scalar docs (`OpenAPIConfig`), and `openapi:export` CLI command.
- **Metrics & Tracing (`karu.metrics`, `karu.tracing`):** Per-`App` zero-global Prometheus `/metrics` (`MetricsConfig`, optional bearer auth, HTTP/DB pool/queue collectors), `RecordingTracer`, per-`App` `OTelTracer` (`OTelConfig` / `TRACING_*` env auto-wiring), automatic HTTP/DB/HTTP-client/queue spans, and W3C `traceparent` extraction/injection (`TRACING_IGNORE_INCOMING_HEADERS`).
- **Readiness Probes & Standalone Reverb:** Opt-in `Routes(ready="/ready")` readiness probe checking DB/Redis connectivity and returning `503` during graceful shutdown drain; standalone `reverb:start` console command.
- **Database:** Migration concurrency locking in `Migrator.run()` and `DB.use_write_pdo()`.
- **Reusable Driver Contract Suites (`karu.testing.contracts`):** Added contract suites for `cache`, `session`, `queue`, `mail` (including live SMTP), `hash`, and `auth` `Users` providers alongside DB, schema, model, storage, rate, and broadcast contracts.

### Changed & Hardened

- **Fail-closed `TRUSTED_PROXIES` default:** `ServerConfig.trusted_proxies` now defaults to `()` instead of `("*",)` so untrusted `X-Forwarded-*` headers are never trusted by default.
- **Graceful worker & server shutdown:** Wired `SERVER_WORKERS` and `SERVER_SHUTDOWN_TIMEOUT` in `serve`, and bounded `Worker.run()` graceful shutdown waits.
- **Lean base packaging:** Base `import karu` stays free of optional extras (`sqlalchemy`, `alembic`, `redis`, `opentelemetry`, etc.).
- **Config exports:** Exported `OTelConfig` from `karu` and `FilesystemsConfig`, `InertiaConfig`, `MailConfig`, `RedisConfig`, `ViewsConfig` from `karu.config`.

## [0.0.1] - 2026-12-21

Initial experimental release of **Karu** *(கரு)* — a full-stack, async-first Python 3.12+ web framework.

> **Experimental:** APIs and internals may change without notice, and this release is not intended for production use.

### Added

- **Core Spine & Isolation:** `App`, `Options`, `Routes`, `Package`/`Registrar`/`builder`, fail-fast `StartupError` boot validation, `ContextVar`-backed `UnitScope` with zero global mutable state, `config`, per-`App` `structlog` logging, `crypt` (HKDF-SHA256 + AES-256-GCM), `date` (controllable `Clock`), `once`, `background`, `on_finish`, and `str`/`number`/`numeric` helpers.
- **HTTP, ASGI & Realtime:** Pure ASGI 3.0 `Kernel` with lifespan, custom `Router` (groups, named routes, parameter constraints), `urls` and signed URLs, encrypted `cookie` support, `middleware` (`HandleCORS`, `TrustHosts`, CSRF, sessions, rate limiting, security headers), SSE, ASGI WebSocket routing, in-process `karu.reverb.ChannelHub`, and `karu.broadcast` (`local`, `redis`, `log`, `null`).
- **Database, Schema & ORM:** SQLAlchemy Core engine (`sqlite` via `aiosqlite`, `postgres` via `psycopg`) with read/write replica routing and sticky writes, fluent `schema.Blueprint` + local Alembic `Operations` (including SQLite table-rebuild emulation), forward-only `migrate`, stateless `@model.dataclass` ORM with 10 relationship types, eager loading, soft deletes, `pagination`, `factory`, `seed`, and `RefreshDatabase`.
- **Validation, Auth & Security:** Pydantic v2 validation facade (`Sometimes[T]`, `rule`, Precognition, `Unique`/`Exists`, file/image rules), `session`, `cache` (single-flight SWR `flexible()`, bounded LRU `memo()`, locks), `redis`, `rate`, `hash` (bounded-pool Argon2id + optional bcrypt), and `auth` (`SessionGuard`, `ViaGuard`, `Ability`, password reset, email verification, `auth.social`).
- **Frontend & Scaffolding:** Sync Jinja2 `view`, `vite` (HMR + manifest + `karuHotFilePlugin`), `head` & JSON-LD, `inertia` v3 (including SSR), and `karu new` (`--api`, `--ssr`, Inertia/React/Vite/Tailwind, `--db`, `--redis`, `--karu-source`) plus `make:*` code generators.
- **Async & Operations:** `event` (sync + queued listeners), `task` (`asyncio.TaskGroup`, `Tick` / `TickRunner`), `queue` (`sync`, `memory`, `database`, `redis`, `discard`, unique jobs, chains/batches, failed jobs), `schedule` (`croniter`, overlap locks), `lottery`, `inspiring`, and `console` CLI.
- **Integrations & I/O:** `storage` (`LocalDisk`, `MemoryDisk`, `S3Disk` via `obstore`, `/storage` sandbox CSP + HTTP `Range`), `httpclient` (`httpx`), `process` (`pipe`/`pool`), and `mail` (`log`, `discard`, `memory`, `smtp`, `resend`).
- **Testing & Documentation:** `TestClient`, `call_asgi`, `RefreshDatabase`, `TestResponse.assert_inertia()`, test fakes (`MailFake`, `QueueFake`, `EventFake`, `StorageFake`, `HttpFake`, `ProcessFake`, `BroadcastFake`), reusable `karu.testing.contracts`, bundled version-matched `karu.docs` guides, and starter `.agents/skills/`.

[0.2.0]: https://github.com/antosubash/karu/releases/tag/v0.2.0
[0.1.0]: https://github.com/antosubash/karu/releases/tag/v0.1.0
[0.0.1]: https://github.com/antosubash/karu/releases/tag/v0.0.1
