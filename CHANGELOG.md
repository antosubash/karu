# Changelog

All notable changes to **Karu** are documented in this file. That includes the `karu-admin` package, which has the same version.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **Admin panel:** the new package `karu-admin` adds a panel at `/admin`, with its own sign-in for the app's users.
- **Admin panel:** `admin:grant`, `admin:revoke` and `admin:members` decide who may use it. `AdminPackage(can_enter=...)` replaces them.
- **Admin panel:** `AdminPackage(resources=(Resource(Post),))` lists the app's models with search, sorting and pages, and shows each record.
- **Admin panel:** `Resource(Post, can_create=..., can_edit=...)` lets admins add and change records, in a form made from the model's columns.
- **Admin panel:** `Resource(Post, fields=..., rules=..., labels=...)` chooses what the form asks for, what the app checks in it, and what the fields are called.
- **Admin panel:** `AdminPackage(can_operate=...)` shows the failed jobs to whom you choose, who can run them again or delete them. They also see the scheduled tasks and how the last run of each went, and can run one now. Run `migrate` for the new table. They can clear a cache store. In an app with workflows they see every run with its history, and can cancel it, or continue one that failed, was cancelled or lost its worker or job. In an app with feature flags they can turn those on or off for everyone, and give the decision back to the app.
- **Admin panel:** **History** shows those same people who changed what in the panel. `admin:prune-history` deletes old entries. Run `migrate` for its table.
- **Admin panel:** the first page shows those same people what needs attention, such as failed jobs, queues that no worker reads, late tasks and migrations that haven't run. `admin:check` lists the same in a terminal, or mails what is new.
- **Admin panel:** `Resource(Post, can_delete=...)` lets admins delete records, and restore those of models with `orm.SoftDeletes`.
- **Console:** `c.secret("Password")` asks a question in a command without showing what is typed.
- **Auth:** `ModelUsers` has `create()`, `model`, `email_field`, `password_field` and `remember_token_field`, so that a package can create a user in any app.
- **Auth:** `redirect_to` of `Authenticate`, `RedirectIfAuthenticated` and `RequireVerifiedEmail` can be a function that returns the address for each request.
- **Views:** a package can bring its own error pages. A route group with `.error_views("billing")` uses `billing::errors/<status>` and `billing::errors/<N>xx` before the app's error views.
- **URLs:** `app.urls.route_path("posts.show", post)`, and `route_path()` in templates, give a route's address without the host. Links made with it stay on the host the visitor is on.
- **Models:** `orm.hidden_fields(Post)` names the fields that must not be shown, for code that works with any model, and `orm.from_key(session, Post, text)` finds the record for a key that isn't in the route, or answers with a 404.
- **Feature flags:** `feature.override(name, value)` gives every check of a flag one value, also of a `Rollout` and for visitors, until `feature.clear_override(name)`. Stored values stay as they are. A check now reads the store with `get_many()`, if it has that: a subclass of a built-in store that replaces `get()` has to replace `get_many()` too.
- **Scheduler:** `app.schedule.run_task(app, task)` runs one task now, due or not, and `app.schedule.key_of(task)` names a task the same way in every process. Listeners of its events can use the database, also when your own code calls `run_due()`, and those events have `started_at` and `by_hand`. `next_due()` returns None for a date that never comes, such as 30 February, instead of raising an error that also broke `schedule:list`.
- **Queues:** `app.queue.waiting_since()` tells since when each queue has had a job that no worker took, to notice that `queue:work` is down or too slow. Check a driver of your own with `contract_lapsed_jobs()`.
- **Workflows:** `workflow.count_runs(status="failed", updated_since=...)` counts runs without loading them. A workflow store of your own needs the same method.
- **Queues:** `app.queue.failed_jobs(limit=50)`, `find_failed()` and `forget_failed()` give typed `FailedJob` records with the job's name, arguments, error and time, on every connection that stores failed jobs.
- **Testing:** `karu.testing.postgres_schema()` gives a test an empty PostgreSQL schema of its own.

### Changed

- **Logging:** log lines cost less, because Karu no longer searches text for secrets that can't hold one. The access log line of a JSON request takes about a third of the time.
- **HTTP:** a small JSON request takes about 20% less time in Karu, which sets up a route's middleware once, finds routes without parameters directly, and copies response headers less often.
- **HTTP:** JSON of plain rows is made about three times as fast, and each middleware that adds a header to a response costs less.
- **Database:** `db.session()` costs less. A block that loads one row takes about 5% less time in Python.
- **Database:** `db.table()` reads cost about 25% less time in Python when the app has run the same query before with other values.
- **Database:** each statement of a session costs a little less time in Python.
- **Views:** resolved template paths are cached when `auto_reload` is off, avoiding repeated filesystem lookups on every render.
- **Validation:** JSON requests with spaces after `:` or `,` (such as standard `json.dumps()` output) now stay on Pydantic's raw-bytes JSON fast path when no string needs trimming or empty-string conversion.
- **Database:** standalone SQLite query-builder reads skip the unnecessary explicit `BEGIN` round-trip, and top-level read-only SQLite sessions skip checking `PRAGMA query_only` before enabling it.
- **Database:** PostgreSQL pooled connections skip the `SELECT 1` pre-ping round-trip when checked out again within 10 seconds of their last return, while still pinging and replacing idle connections.
- **Database:** retry-safe standalone PostgreSQL query-builder reads run in `AUTOCOMMIT` mode, eliminating implicit `BEGIN` and `ROLLBACK` round-trips per query.
- **Database:** top-level read-only PostgreSQL sessions (`db.session(read_only=True)`) start directly in `READ ONLY` mode instead of sending a separate `SET TRANSACTION READ ONLY` statement.

### Fixed

- **Cache:** clearing or pruning a `file` cache no longer holds up other requests while it deletes the files.
- **Logging:** log lines and debug error pages redact secrets in more forms: `x-api-key=x`, `password: x`, JSON inside a string, whole `Cookie` and `Authorization` headers, `--password x`, encoded query strings, tokens in `https://` addresses, and in the keys, paths and enum members of logged values. Text such as `token: expired` therefore loses its next word.
- **Tracing:** what `OTelTracer` sends to a trace collector is redacted as log lines are: exception messages and tracebacks, span names and attributes. `Options(log_secret_keys=...)` applies there too. An object in an attribute is also written as in a log line: a dataclass or model as its fields, any other as its `repr()`. Pass `str(value)` for its text. A `TelemetryTracer` of your own still gets everything as it is.
- **Errors:** debug error pages also hide the names in `Options(log_secret_keys=...)` and secrets in the `Referer` header.
- **Logging:** a name in `log_secret_keys` also covers longer names that end in it, as the built-in names do: `pin` covers `user_pin`.
- **Queues:** retrying a failed job twice at the same moment queues it once, if the app's cache is shared. A failed job that can't be read gives a `QueueError` instead of a `ValueError`.
- **WebSockets:** an HTTP request with the method `WEBSOCKET` answers with a `404`. It ran the WebSocket handler of its path without the origin check.
- **Database:** deleting a row that `ON DELETE RESTRICT` protects raises `ForeignKeyViolationError` on PostgreSQL 18 too. It was a plain `DBError`.
- **Testing:** when the server closes a WebSocket, `client.websocket()` now tells the handler that the client has gone, as a real server does. Before, a test waited 5 seconds at the end of the `async with` block and then cancelled the handler.
- **Models:** `orm.from_route()` answers with a `404` instead of a `500` for a key that the column can't have, such as a too large number on PostgreSQL or a date without a time zone. It finds records by an enum whose values are numbers.
- **Models:** `orm.from_route()` raises an error for a model whose primary key has several columns. It used the first column alone, which could find the wrong record. Set `__route_key__` to a unique column.

## [0.2.2] - 2026-12-25

`0.2.2` fixes the problems that turned up while building sample apps on `0.2.1`, and adds written and checked standards for modules and packages, code generators that write wired and typed code, server-side rendering and `--reload`.

**Everyone should upgrade:** open WebSockets now end with the login, and signed-out browsers no longer keep private pages.

**This is not a drop-in patch release:** although only the last number changed, several changes are breaking. Read the upgrade guide first.

### Upgrading from 0.2.1

1. **Install it:** `uv lock --upgrade-package karu && uv sync`. The app now refuses to start when a setting needs an extra that is not installed, and names the extra. An app that `0.2.1` made with `--db postgres` also needs `uv add --dev "karu[sqlite]"` to run its database tests.
2. **Check your database:** run `python main.py migrate:check`. It lists rules that `0.2.1` made wrongly (`t.unique("a", "b")` covered only `a`) and values that don't fit their column. It changes nothing. Repair them as the database guide shows under [repairing rules](https://github.com/antosubash/karu/blob/v0.2.2/packages/karu/src/karu/docs/database-and-migrations.md#repairing-rules-that-021-made-on-one-column) and [correcting values](https://github.com/antosubash/karu/blob/v0.2.2/packages/karu/src/karu/docs/database-and-migrations.md#correcting-values-that-021-stored-on-sqlite).
3. **Run `migrate` before new processes take traffic:** `/ready` answers `503` while migrations are pending.
4. **Replace all servers together:** channel authorization tokens have a new format, and servers of the two versions refuse each other's tokens.
5. **Live props:** copy `resources/js/lib/karuLive.ts` from a new app.
6. **Camera, microphone, location, `<object>`, `<embed>` or a `<base>` on another origin:** HTML pages now forbid these by default. Where your pages use one, set `SecurityHeaders` in your middleware to allow it.
7. **Run your tests and type checker**, and go through the entries below that are marked **Breaking**.

### Security

- **Live updates follow the login:** a WebSocket is closed (code `4001`) when its user logs out, gets a new password, or is replaced by another login in the same session, on every server. Clients connect again on their own and are checked again. Call the new `karu.broadcast.disconnect_user(user)` or `remove_from_channel(channel, user)` when your app blocks a user or removes them from a room.
- **Private pages after a logout:** Inertia pages of signed-in users are encrypted in the browser's history (over `https` or on `localhost`), and the history is cleared when the login ends. HTML pages of signed-in users are sent with `Cache-Control: no-store` unless you set the header.
- HTML pages get a content policy and a permissions policy by default (see below).
- With `APP_DEBUG=true`, the AI provider's response is no longer sent to the browser. The production "page expired" answer no longer mentions cookie settings.

### Added

**Apps and code generators**

- **One standard shape for every module:** the `building-modules` skill shows how a model, handler, policy, job, event, command, page and test look, and `contract_app_structure(app)` in `karu.testing.contracts` checks an app against it. New apps run it in `tests/test_standards.py`; the testing guide shows how to add it to an older app.
- **Reusable packages:** the `building-packages` skill, `contract_package(package)` and `make:package <name>`.
- `make:model` and `make:migration` take fields, such as `make:model Post author:User title body:text 'published_at?' -m -f`. `make:event` is new.
- `karu new --api` and `--ssr` write `AGENTS.md` and the skills too.
- New apps have light and dark styles, right-to-left support and a `<DateTime>` component, and ruff there also checks annotations, names, blocking calls and calls that go around Karu.
- **Server-side rendering** for the React app from `karu new`: `pnpm run build:ssr`, `pnpm run ssr`, then `INERTIA_SSR_ENABLED=true`.
- A step-by-step guide, "Build Login": sign-up, login, email verification and password reset.

**Web, data and services**

- `auth.require_user(User)` returns the signed-in user or answers `401`. `request.session` works like a `dict`.
- `shareable()` routes and groups serve pages that CDNs and proxies can cache.
- `request.query_int(name, default)`.
- `CheckViolationError` for a failed `CHECK` constraint, `TooManyAttemptsError(field=...)`, and `ServiceUnavailableError` (`503`).
- `drop_unique()`, `Schema.unique_constraints()`, `migrate:check` and `change(using=...)`, which says in SQL how a column's values become the new type.
- **Search:** `__search_relations__` indexes a model again when a related record changes. `__search_filter_only__` fields can be filtered and sorted but don't match search text; run `search:import` after adding it.
- **Storage:** `storage.store_upload()` saves an upload under a random name with a safe extension, and `STORAGE_PUBLIC_DRIVER=s3` moves the public disk to a bucket.
- `app.http.public_only()` makes a client for URLs that users supply: it connects to public addresses only.
- `app.notifications.inbox(user)` lists, counts, marks as read and deletes a user's database notifications.
- `make_password_reset_sender()` and `make_verification_sender()` take `queue=True`.
- `PasswordBroker(resend_seconds=60)` sets how long an address waits for its next password reset link.
- The `karu[webhooks]` extra and a guide section on signing and checking webhooks.
- **Languages:** template filters and `karu.i18n.format_*` functions that format dates and numbers for the current language (with `karu[i18n]`), and `text_direction()`.
- **Feature flags:** `Rollout(percent)`, and `IdentifyVisitor` with `feature.visitor(request)` for signed-out visitors.

**Running and testing**

- `--reload` for `serve`, `queue:work`, `schedule:work` and `reverb:start`.
- Startup checks warn about misspelled settings, unrun migrations, missing driver tables, unreachable services and risky production settings.
- With `APP_ENV=local` or `testing`, or `APP_DEBUG=true`, a template that shows or loops over a missing variable logs a `view.undefined` warning. `set_locale()` with an unknown language says how to add it.
- `queue:show <uuid>` prints a failed job with its whole traceback.
- `assert_query_count()` and `record_queries()`, `TestResponse.chat_text()`, and `acting_as()` for `via()` guards.

### Changed

**HTTP and routing**

- **Breaking:** HTML pages get `Content-Security-Policy: base-uri 'self'; object-src 'none'` and `Permissions-Policy: camera=(), geolocation=(), microphone=()`. A header that a response already has is kept.
- **Breaking:** `request.validate()` refuses a body that is neither JSON nor a form with a `415`, and broken JSON with a `400`.
- **Breaking:** a missing or empty field says `The {field} field is required.`. Translate the new sentence and update tests. An empty upload has the error type `file_type`, so move a `messages()` entry for its `value_error` to that key.
- **Breaking:** form and query keys with brackets (`tags[]`, `user[name]`, `items[0][name]`) give lists and objects. They were silently ignored. If you worked around this with aliases such as `tags[]`, use the plain name. Keys that contradict each other, or nest more than `Limits(max_depth=10)` levels, are a `400`.
- **Breaking:** a page number below 1 or past the largest offset is a `400`.
- **Breaking:** `Response` takes its fields by name: write `Response(body=data)`.
- **Breaking:** `router.resource()` and `singleton()` need a handler for every action that `only=` or `except_=` doesn't leave out, and refuse unknown action names.
- **Breaking:** a handler or fallback that returns something other than a `Response` raises a `TypeError` that says so.
- **Breaking:** OpenAPI `operationId`s are the route names, and routes with several methods keep the method in the id. Regenerate your clients.
- OpenAPI operations get a default tag from the route name or path; `.openapi(tags=[])` leaves it out.
- A missing row (`get_one()`, `one()`) answers `404` and a duplicate unique value `409`, instead of `500`.
- A `fallback()` inside a route group runs behind the group's middleware. Put it in your web group to give the 404 page the visitor's language and session.
- `Throttle` after `Authenticate()` counts signed-in users one by one. Pass `key_fn=lambda request: request.ip_network` to count by network as before.
- A route with parameters, such as `/{locale}`, may cover the health and readiness paths.

**Database**

- **Breaking:** on SQLite, the query builder returns `Decimal` for decimal columns and their totals, as on PostgreSQL. In JSON, that is text (`"19.90"`).
- **Breaking:** SQLite refuses a decimal that is too large for its column or has more than 15 digits, a fraction or text for an integer, and text for a number. Saving an unknown enum value raises on both databases.
- **Breaking:** `primary()`, `unique()` and `index()` take the name of the rule only as `name=`.
- `Schema.create()` refuses `drop_*()`, `rename_column()` and `change()`, which it ignored. `create()` and `alter()` refuse rules, indexes and changes on columns the table doesn't have.

**Jobs, workflows, broadcasting and AI**

- **Breaking:** dispatching a job or queued event with missing, unknown or wrongly typed arguments raises `TypeError`.
- **Breaking:** on the `sync` queue, a job that fails after a commit is reported and no longer raises.
- **Breaking:** `schedule:work` and `schedule:list` refuse unknown command and job names.
- **Breaking:** `ctx.parallel()` needs a `key=` in any task other than the one that runs the workflow or step, such as under `asyncio.gather()`. To continue a run that is under way, give every `ctx.parallel()` there its old group number as the key (`key="1"` for `parallel:1`).
- A broadcast that can't be sent is reported and not raised. If you relied on the exception, call `app.broadcaster.publish_message()`. A queued event (`broadcast_queued = True`) on a worker queue is tried again, and raises only when it can't be queued inside a transaction.
- **Breaking for custom broadcast code:** a `BroadcastDriver` needs `end_access(user, channel)`, a `BroadcastRecorder` `record_ended_access(user, channel)`, `ChannelAuthSigner.sign()` takes `access=`, and `verify()` returns the `Access` or `None`.
- An error in `on_message` keeps the WebSocket open and answers `karu:error`. A client that keeps sending more than 20 frames a second is read more slowly (`serve(max_frames_per_second=...)`). Live props spread their reloads on busy channels.
- **Breaking:** `ai.chat()` refuses messages over 32,000 characters (`max_message_length=`), a request to a model may take 100 seconds (`AI_TIMEOUT`), the app refuses to start when the named AI provider is unknown or not installed, and a `FallbackModel` with `request_timeout` on only some models raises unless `AI_TIMEOUT=0`.

**Storage, mail and operations**

- `PasswordBroker.send_reset_link()` sends at most one link a minute to an address, and returns `False` for a request that comes sooner. Answer the same whether it returns `True` or `False`, and tell people to wait a minute before they ask again. `resend_seconds=0` sends every time; if your app limits this itself, you can remove that limit.
- **Breaking:** the app doesn't start when a private disk is mounted at another path than its URL setting, or an `http://` S3 endpoint lacks `S3_ALLOW_HTTP=true`. Public files are sent with `Cache-Control: public, max-age=3600` (`STORAGE_PUBLIC_CACHE_CONTROL`).
- `Client.retry()` raises `HttpRetryWarning` on a `POST` or `PATCH`, which is sent once. Pass `allow_non_idempotent=True` or `False`. Test runs that turn warnings into errors fail on it.
- With `APP_ENV=local`, the `log` mailer prints message bodies to stderr, so that you can open verification and reset links.
- Requests are logged at `info` in production too (`LOG_ACCESS_LEVEL=off` or `debug` to change it). Throttled routes and logins answer `503` while the cache is down.
- `route:list` is sorted by path, and "Listening on" is printed once the server is bound.

**Testing**

- **Breaking:** every `TestClient` fake, `fake_disk()` included, works only inside `with`, and one that is never entered raises.

**Generators and new apps**

- **Breaking:** `make:policy Post` writes `PostPolicy` to `app/models/post_policy.py`, `make:mail` writes to `app/mails/`, and `make:listener` needs `--event`. Existing files stay.
- `make:model`, `make:listener`, `make:workflow` and `make:handler` wire and type what they write.
- New apps have one handler module per resource, store `email` in lower case, run `git init`, and include the `schedule` extra. `--api` apps have `/ready` and OpenAPI. Existing apps don't change; to store emails in lower case, add a `@validates("email")` method that returns `email.lower()` to `User` and lower the stored addresses.
- `request.session` is typed as `Session` instead of `Any`, and misspelled imports from `karu.ai`, `auth`, `cache`, `queue`, `redis` and `session` are reported, so a type checker may find new mistakes.

### Fixed

- Unexpected errors are logged with their traceback, also from sockets, jobs, scheduled tasks and background work. With `render_errors=True`, every error status shows the `Error` page, and a login lockout shows on the form. The debug and production error pages are easier to read.
- Redis outages no longer fail requests that only broadcast, are logged once, and clients reconnect to load what they missed.
- `t.unique("a", "b")` and `t.index("a", "b")` cover both columns. Decimals on SQLite no longer drift. Changing a column's type on SQLite stops with an error instead of losing values. A wrong column name in `drop_column()` is explained.
- A generated OpenAPI client works against the API: statuses, errors, query models and paginators are described.
- Signed storage links work inside a prefixed route group, and a missing S3 bucket says so.
- Two `ctx.parallel()` calls side by side could get each other's results after a replay.
- `workflow:list` shows whole run ids, database and connection errors in commands are short, unknown drivers list the valid values, and `migrate:status` shows migrations that are no longer registered.
- A new `--db postgres` app can run its database tests, and `.env.example` names the chosen services.
- Route conflicts are no longer reported for routes whose parameter types can't match each other.
- A route number past 64 bits is a `404`, `old()` of an empty box is empty, `client.stream(...).sse()` doesn't split events on U+2028, and `__route_key__` may be a `ClassVar[str]`.

## [0.2.1] - 2026-12-24

Feature-complete `v0.2.1` release of **Karu** adding localization, AI agents, SQLAlchemy models in place of `karu.model`, scoped feature flags, multi-channel notifications, full-text and vector search, realtime live Inertia props, durable replayable workflows with v2 primitives, OpenAPI AST introspection, expanded CLI generators & `docs:search`, full `.env`/`Config` wiring, Playwright browser E2E, and CI/release hardening.

There is no `0.2.0` release: `0.2.1` is the first release after `0.1.0`.

### Upgrading from 0.1.0

**Everyone should upgrade:** `0.2.1` fixes login security. The main steps are here; also read every entry below that is marked **Breaking**.

1. **Models:** `karu.model` is gone. Rewrite your models with SQLAlchemy as the [upgrading guide](packages/karu/src/karu/docs/upgrading.md) shows. The rewrite itself changes no tables or data.
2. **Logins:** everyone has to log in once more, and setting `session.user_id` no longer logs a user in. Use `SessionGuard.login()`.
3. **Names:** `karu.str`, `karu.json` and `karu.date` are now `karu.strings`, `karu.jsonlib` and `karu.dates`; `karu.web.json()` is now `json_response()`; wildcard routes are `{path:path}`; `abortf()` is gone; and the request is passed as `request=`, not `r=`.
4. **Frontend:** add `serverHead: true` to `createInertiaApp` if you use `head=Head(...)`.
5. **Queues:** let the queue drain before you upgrade. If you set `QUEUE_DEFAULT`, it now takes effect.
6. **Packages:** use `httpx2` where you passed `httpx` objects to Karu, install `karu[social]` for social login, and replace `Sometimes` and `UNSET` with Pydantic's `MISSING`.
7. **Commands:** declare options with Click's `params`.
8. **Storage:** signed URLs made before the upgrade stop working, as do password reset links and signed links to routes with a domain of their own.
9. **Custom drivers, stores and providers:** run Karu's contract tests again. Several interfaces changed.
10. **Removed settings and services:** `DB_IDLE_PING`, `LOG_ACCESS_LEVEL=none`, the Resend mailer and the `mysql` and `websockets` extras are gone. A misspelled value of a log, session `SameSite` or hash driver setting now stops startup.
11. **Guessed names:** plurals changed for some words, such as `hero` to `heroes`. Check the tables named by `constrained()` and factories, and resource route parameters.
12. **SQLite dates:** dates are now stored in UTC. Rewrite columns that hold rows with another offset, or they no longer match.
13. **Stricter rules:** bulk writes refuse queries with clauses such as `limit()`, rules on list items check at most 1,000 items, and some cache, feature flag and validation rules are stricter.

### Added

- **Localization (`karu.i18n`):** Translate an app with gettext `.po` files (`Options(locales_path=...)` and the `karu[i18n]` extra, which installs Babel). `SetLocale` picks the language from the user's `preferred_locale`, the session, or the browser. Python code, Jinja templates, React pages (`useI18n`), validation and error messages, notifications, auth emails and queued jobs all follow it. `i18n:extract` collects the text, `i18n:check` and `assert_translations_complete()` find what is missing, and packages can bring their own translations. The starter app is in English and Spanish.
- **AI agents (`karu.ai`, optional extra `karu[ai]`):** Pydantic AI agents get the app's model (`AI_MODEL`, `Options(ai_model=...)`), its API keys from `.env`, and its tracer through the `ai.Karu()` capability. `ai.chat()` streams answers in the Vercel AI SDK's format and saves the conversation, also when the client leaves halfway. Conversations are kept in SQLite or PostgreSQL (`ai.conversations_migration()`, `ai:prune`) and belong to one user. Tests use `client.fake_ai()` and `contract_conversation_store`. The starter app has a chat page.
- **SQLAlchemy sessions (`db.session()`):** Use classes mapped with SQLAlchemy's ORM in Karu's transactions, together with the query builder. `db.session(read_only=True)` can read from a replica. `karu.orm.UtcDateTime` is a column type that stores dates as the query builder does.
- **Models with SQLAlchemy (`karu.orm`):** A base class for SQLAlchemy models, with mixins for timestamps, UUIDv7 and ULID keys and soft deletes, column types that store the same values as before, hidden and encrypted columns that stay out of JSON, logs and queues, events and hook methods, pages of a `select()`, and factories, search indexes, `ModelUsers` and `Unique` and `Exists` rules that take these models. The starter, new apps, `make:model` (which also writes `app/models/base.py`) and the guides use them. They replace `karu.model`; the new [upgrading guide](packages/karu/src/karu/docs/upgrading.md) shows how to rewrite one.
- **Scoped Feature Flags (`karu.feature`):** Per-`App` `FeatureManager` with `UnitScope`-isolated memoization, `MemoryFeatureStore`, `DatabaseFeatureStore` (`features_migration()`), `feature.for_everyone()` to activate, deactivate or forget a flag for every stored scope, `RequireFeature` route middleware, `feature:purge` CLI command, `FeatureFake`, and `contract_feature_store`.
- **Notifications (`karu.notification`):** Multi-channel `NotificationManager` (`mail`, `database` with `notifications_migration()`, `broadcast`, `ShouldQueue`), custom channels, `NotificationFake`, and `contract_notification_channel`.
- **Full-Text & Vector Search (`karu.search`, `karu.db`):** `SearchManager` with 4 engines (`Null`, `Memory`, `Database` with `search_documents_migration()`, `PgVector` with `pgvector_documents_migration()`), model lifecycle auto-sync, `without_syncing_to_search()`, `search:import` / `search:flush` / `search:status` CLI commands, `SearchFake`, `contract_search_engine`, and `Query.where_full_text()` / `Query.order_by_vector_distance()`.
- **Realtime Live Inertia Props (`karu.inertia`):** `karu.inertia.live()` (`LiveProp`) and `broadcast_live()` over Reverb, the starter's `karuLive.ts`, which connects Inertia's own live props to Reverb at `/ws`, and `AssertableInertia.has_live()`.
- **Durable Workflows (`karu.workflow`):** Deterministic replayable `karu.workflow` (`Workflow`, `WorkflowContext`, `WorkflowManager`, `MemoryWorkflowStore` / `DatabaseWorkflowStore` with `workflows_migration()`, persistent per-run `WorkflowRun.queue`, `workflow.run` / `workflow.step` tracing spans, `workflow:list` / `workflow:inspect` / `workflow:cancel` / `workflow:retry` CLI, `WorkflowFake`, `contract_workflow_store`).
- **Workflow v2 Primitives (`karu.workflow`):** Per-step `tries`/`backoff`/`timeout` and `ctx.fatal()` (`FatalStepError`), deterministic `ctx.parallel()`, typed `Inbox[T]` (`receive()`/`drain()`), HMAC-signed `ctx.claim_token()` / `verify_claim_token()` / `resume_with_token()`, and `RunSummary` / `RunFilter` / `WorkflowManager.runs()`.
- **Workflow operations (`karu.workflow`):** `ctx.resume_url()` and `resume_routes()` for signed links that resume a run (`GET` asks for confirmation, only `POST` resumes; the link carries its token in the query, which Karu does not log, so links sent by an earlier unreleased version stop working), the events `RunCompleted`, `RunFailed` and `RunCancelled`, `workflow:recover` to queue runs again that lost their queue job, and `workflow:prune` to delete old finished runs. A custom `WorkflowStore` needs the new `list_stranded` and `prune_runs`.
- **Debounced jobs (`karu.queue`):** `@job(debounce_for=..., max_wait=...)` with an optional `debounce_id()` runs only the latest of several dispatches. The state is kept in the cache, so shared queues need a shared cache store.
- **OpenAPI AST Introspection & CLI Generators (`karu.openapi`, `karu.scaffold`, `karu.docs`):** Automatic OpenAPI introspection for in-body `request.validate()` / `request.validate_query()` calls and route/stack middleware (`Authenticate`, `Throttle`, `HandlePrecognition`); `make:notification`, `make:workflow`, `make:mail`, and `make:policy` generators; and standalone/app `docs:search` (`karu.docs.search_docs()`).
- **Config Wiring, Middleware & Helpers:** Full `.env`/`Config` wiring (`FeaturesConfig`, `SearchConfig`, `WorkflowConfig`, `MetricsEnvConfig` with `METRICS_*` & `SecretStr` auth token, `OpenAPIEnvConfig` with `OPENAPI_*`, `S3_FORCE_PATH_STYLE`, `LOG_FORMAT`, `LOG_ACCESS_LEVEL`, `TRACING_SAMPLE_RATIO`, `TRACING_HEADERS`, `TRACING_IGNORE_INCOMING_HEADERS`) and `Callable[[App], ...]` store/engine factories on `Options`; `PreventStaleDatabaseReads`, `MiddlewareStacks.reverb`, and `karu.strings.plural()` / `karu.strings.singular()`.
- **Contract Coverage & Playwright Browser E2E:** Expanded driver contract suites (`FailoverStore`, `PgVectorSearchEngine`), Playwright browser E2E suite (`tests/e2e/`) with a CI `e2e` job, and expanded utility module unit tests.

### Changed

- **Concurrent requests in tests:** Under `refresh_database()`, requests that open transactions or sessions at the same time now wait for each other instead of failing with `TransactionConcurrencyError`.

- **Breaking:** `karu.model` is replaced by SQLAlchemy models (`karu.orm`). The [upgrading guide](packages/karu/src/karu/docs/upgrading.md) shows how to rewrite them. Tables and stored data don't change.
- The database extras need `sqlalchemy>=2.1`.
- Database errors no longer list the parameters of a statement, which can hold secrets.
- Karu's own validation rules use the names from a model's `labels()`, as Pydantic's messages already did.
- The app doesn't start when `APP_LOCALE` is not a language name such as `es` or `pt_BR`.

### Fixed, changed and hardened

- **Workflows survive dead workers:** A worker now leases the run it is working on (`lease_token` / `leased_until` on `workflow_runs`), so a run whose worker died continues when the queue redelivers its job, and `workflow:retry` accepts any run that hasn't completed and that no live worker holds. A worker that dies can no longer lose a signal it was reading or start a child workflow twice. Using a step name or an explicit `key=` twice in one run fails the run instead of silently replaying the first result. `WORKFLOW_STORE` defaults to `database` (add `workflows_migration()`), and to `memory` in tests.
- **Workflows take the same path on every replay:** A step or `parallel` branch that failed for good now raises `StepFailedError` in every turn instead of running again, so a handled failure stays handled; catch that instead of the step's own exception. `except Exception` around a sleep, wait or child no longer swallows the wait. Names inside a step no longer clash with, or shift, names outside it. `cancel()` starts no further steps, and the run can't be retried while the active one is still going. A queue that is briefly down no longer fails a run that starts a child, awaiting a cancelled task fails the step instead of stopping the worker, tries are counted across turns, and a long backoff frees the worker. A short database error no longer fails the run. `workflow:retry` tries only what ended the run again, including a failed child or a timed-out wait, and keeps failures that the workflow handled. Also, a signal sent inside a transaction can't leave its run waiting, and `workflow:inspect` hides resume links and claim tokens. A custom `WorkflowStore` no longer needs `update_status`; its `consume_signal` and `drain_signals` must return the already recorded event when called again with the same `event_key`, `renew_lease` must return the run's status, or `None` when the lease is lost, and a cancelled run must keep its `leased_until`. Runs started by an earlier unreleased version should finish or be deleted before upgrading.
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
- **Startup, logging and console fixes:** When startup fails, the shutdown hooks that a package registered after its startup hooks are skipped if those never ran. Records sent through Python's `logging` reach the app logger in `main.py` commands and ASGI servers.
- **Configuration checks:** A misspelled `LOG_CHANNEL`, `LOG_LEVEL`, `LOG_FORMAT`, `LOG_ACCESS_LEVEL`, `SESSION_SAME_SITE` or `HASH_DRIVER` now stops startup instead of being ignored. To turn access logs off use `LOG_ACCESS_LEVEL=off`: `none`, `false` and `0` are gone. A blank variable (`APP_URL=`) means the default for text values too, except `DB_URL` (no database), `CACHE_PREFIX` and `SESSION_PREFIX`, relative SQLite `DB_READ_URLS` resolve against the app root, and `r.env.choice()` gives packages the same check.
- **Secrets in logs and output:** Redaction now covers keys and URL parameters such as `db_password` and `github_token`, dataclasses, Pydantic models and other objects (`log_extra_processors` receive these as redacted mappings or text), and database passwords with `/`, `?` or `#`. `info`, startup errors and the errors that logging prints about itself are redacted as well. `serve` and `reverb:start` turn off Uvicorn's own access log, which contains query strings. `scrub_processor` no longer takes `extra_secret_keys`: use `make_scrub_processor(keys)`.
- **Breaking: daily log files:** `LOG_CHANNEL=daily` writes straight to `karu-YYYY-MM-DD.log` (UTC) instead of renaming `karu.log` at midnight, which lost lines when several processes logged to it.
- **Console fixes:** `APP_ENV=prod` asks for confirmation like `production`, `key:generate` asks before it replaces a production key, `--isolated` refuses a cache that other processes can't see, text such as `:key:` is no longer printed as an emoji, and an error in a startup hook prints a clean message instead of a traceback.
- **Restarts and cancelled startups:** A cancelled startup runs the shutdown hooks. A tracer built from a config works again after a restart. The app no longer closes an `Options.http_client` or shuts down an `Options.tracer` that you passed. Sampling follows the caller's decision, so traces are no longer recorded in part.
- **Helper fixes:** `NaN` and infinity, also as `Decimal`, are `null` in JSON that is sent to clients. JSON writes enum, `None`, boolean, date and `Decimal` keys like values. `dates.start_of_day("2026-07-01")` is the local day. Numbers of any size can be formatted, and HTTP client headers that differ only in case are sent once.
- **Breaking: plurals:** Words such as `movie`, `cache`, `hero` and `radius` now have the right plural and singular. This changes inferred names, such as the table that `constrained()` references (`heroes`, was `heros`) and a resource's route parameter (`{movie}`, was `{movy}`). Name the table or rename it, and rename the handler's parameter.
- **Database fixes (`karu.db`, `karu.schema`):**
  - SQLite schema changes no longer lose data: adding a column with a default inside a migration deleted the rows that reference the table, and a rebuild dropped expression indexes, triggers and unnamed checks. Foreign key columns can be added to an existing table, indexed columns can be dropped (not while a view or trigger uses them), foreign keys on columns are named `fk_<table>_<column>` (`drop_foreign()` finds older ones by that name too), and `t.primary()` works in `alter()`. Migrations can change tables that others reference: they run with foreign keys off, check them before the commit, and so don't cascade deletes. `schema.transaction()` does the same in your own code.
  - `count()` and the other aggregates are right for distinct, grouped and union queries, and unions are ordered and limited as a whole. `where_raw()` fragments get parentheses and can use the same parameter names, `order_by()` and `having()` accept raw expressions and aliases (an alias comes before a table column with the same name; write `table.column` for that), and `db.table(...).chunk()` respects `limit()`.
  - On PostgreSQL, `where()` and `where_in()` match uuid, date, datetime and bytes columns, and strings against numbers. Write results report the real row count. `insert_many()` and `upsert()` send large batches in parts, so `ExecResult.lastrowid` is `None` after several rows; use `returning=`.
  - `db.transaction()` on SQLite takes the write lock at the start, so concurrent transactions wait instead of failing, and datetimes with a time zone are stored in UTC. Rows saved earlier with another offset keep it and no longer match, so rewrite those columns in UTC. Raw SQL accepts datetimes and `Decimal` as parameters there.
  - Every after-commit callback runs even when one fails.
  - `schema:dump` covers views, triggers and expression indexes on SQLite, and vector columns on PostgreSQL. PostgreSQL dumps made by `0.1.0` wrote `%` as `%%`; run `schema:dump` again if yours contains one.
  - Reads and bulk inserts through `db.table(...)` do less work per query and per row.
  - `without_foreign_key_constraints()` runs its block in one transaction, as it already did on PostgreSQL. The database extras need `alembic>=1.18.5`.
- **Breaking: `db.use_write_pdo()` is now `db.use_writer()`**, and the column modifier `unsigned()`, which did nothing, is gone. So is the unused `lock=` argument of `Migrator()`; pass it to `run()` or `fresh()`.
- **Breaking: guessed table names use real plurals:** `t.foreign_id("status_id").constrained()` references `statuses`, `person_id` references `people`, and `hero_id` references `heroes`. Factories for tables guess in the same way, so `media` gives `medium_id`. Pass the table name, or `foreign_key=`, if yours differs.
- **Breaking: bulk writes refuse what they can't apply:** `update()`, `delete()`, `increment()` and `decrement()` raise `ValueError` when the query has `limit()`, `offset()`, `group_by()`, `having()`, `distinct()` or a filter on another table. They used to ignore it and change every matching row.
- **Inertia pages:**
  - Head tags set with `head=Head(...)` now change on each visit to another URL, not only on the first page load. **Breaking:** add `serverHead: true` to `createInertiaApp` in `resources/js/app.tsx`, or Inertia's client removes these tags when the page starts. Print them in the root view with `{{ inertia_head }}`. The prop name `head` is now reserved.
  - `InertiaMiddleware(render_errors=True)` reports server errors, and runs the app's own `Errors(render=...)` before it falls back to the `Error` page. Before, a `500` or `503` shown on that page was never reported.
  - Page URLs stay percent-encoded, so paths with spaces or non-ASCII letters no longer cause wrong history entries or reload loops. `inertia.location()` accepts them too.
  - A flash value set and shown in the same request no longer appears again on the next page.
  - `inertia.scroll()` also takes `Paginator` and `SimplePaginator`. A value without pages now raises `TypeError` instead of sending scroll data that never loads more.
  - Partial reloads with a dotted path in `only` or `except`, such as `only: ["auth.notes"]`, or with just `except`, load the right props.
  - `preserve_big_integers` covers integers inside models, dataclasses, paginators and sets.
- **Hidden model fields in JSON:** `model.hidden()` fields, such as password hashes, were written when the models were in a generator, `map()`, set or deque instead of a list, or in a field of a Pydantic model. They are now left out there too, also from `model_dump()` and broadcasts.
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
- **Breaking: more of the work is done by the packages Karu already installs:** These replace Karu's own versions. Starlette 1.11.2 and Pydantic 2.14 are now the minimum.
  - `Sometimes[T]` and `UNSET` are gone. Write `name: str | MISSING = MISSING` with `MISSING` from `pydantic`, and test `form.name is MISSING` instead of `form.name.is_set`.
  - Starlette's `FileResponse` sends files. A `Range` header with any part past the end of the file now gets 416 instead of the valid parts, and `Range` applies to `HEAD` too.
  - SQLAlchemy checks every pooled connection before use (`pool_pre_ping`). `DB_IDLE_PING` and `idle_ping_seconds` are gone.
  - `SecretStr` is a subclass of Pydantic's. The JSON encoder still refuses it.
  - Models that share a class name appear once each in the OpenAPI document, under names that include their module, such as `app__billing__User`, instead of `User` and `User_2`.
- **Breaking: `httpx2` instead of `httpx`:** `karu.httpclient` and `karu.testing` now use [`httpx2`](https://github.com/pydantic/httpx2), the maintained successor with the same API. Where your code passes `httpx` objects to Karu or catches its exceptions, import `httpx2` instead.
- **Breaking: commands declare their options with Click:** Give a command `params = (click.Argument(["name"]), click.Option(["--limit"], type=int))` and read `c.params["limit"]`. This replaces `usage`, `accepted_options`, `value_options`, `c.args`, `c.options` and the helpers `flag_value`, `has_flag`, `positional_args` and `parse_options`. Click converts the values and writes the help text. Karu's own commands refuse an option with an empty value, such as `--queue=`. A wrong option now exits with 2 instead of 1, options go after the command's name, and a command without `params` takes none. A `serve` command of your own must set `manages_lifespan = True`, because the name alone no longer stops Karu from starting the app around it. `c.require_app()` and `c.require_service(...)` end a command with an error when the app, or that part of it, is missing.
- **Breaking: social login needs `karu[social]`:** [Authlib](https://authlib.org) now does the OAuth exchange and checks the provider's `id_token`: its signature against the provider's published keys, then its issuer, audience, expiry and nonce. Google and Microsoft logins work without extra setup; before, every login that returned an `id_token` failed unless you wrote a verifier. `id_token_verifier` and `allow_unverified_id_token` are gone: a provider of your own sets `jwks_url` and `issuers` instead. An overridden `_fetch_userinfo` no longer receives the access token, because the client adds it. `SocialUser.claims` holds the checked `id_token`, `email_verified` is always `False` for Microsoft, and GitHub's public email is now checked against the account's verified addresses.
- **Breaking: logins are tied to the user class and password:** A session or remember cookie is now signed together with the class of the user and the current password hash. A new password, a password reset and `logout_other_devices()` therefore end logins with every session driver, and a guard only accepts its own class of user. When you upgrade:
  - Everyone has to log in once more.
  - Setting `session.user_id` no longer logs a user in. Use `SessionGuard.login()`.
  - `SessionGuard.logout_other_devices()` returns nothing, and `SessionGuard(session_store=...)` and `Users.find_by_remember_token()` are gone.
  - `SessionStore.write()` takes `existing=` and returns whether it stored the session, so a request that ends after a logout can't bring the session back. Custom stores need the change; `contract_session_store` checks it.
  - `Users.update_password()` takes `verified=`, the only hash it may replace, and returns whether it stored the new one, so `logout_other_devices()` and the new `guard.change_password()` can't undo a password reset that happens at the same moment. Custom providers need the change; `contract_users_provider` checks it.
  - `hash_reset_token()` takes the user's id as well, and reset links sent before the upgrade stop working.
  - `verify_email_request()` stores the verification through `Options.users`. For a user that lives in another provider, pass `users=`.
- **Breaking: signed links are tied to their domain:** A link to a route with a fixed domain other than that of `APP_URL` only works there, `expires` can't be listed in `ignore=`, and repeated query parameters must keep their order. Links to such routes that were signed before stop working.
- **Login and session fixes:** "Remember me" works on several devices and expires on the server. `logout()` no longer depends on `LoggedOut` listeners. Login, logout and `session.regenerate()` replace the CSRF token. `find_by_email()` finds an address as typed or in lower case. A damaged password hash is a failed login instead of an error. The default guard can change passwords outside a request. A cookie session that is too large drops the old form input before it fails. Saving a session no longer pins reads to the primary database, and the file store no longer blocks the event loop.
- **New passwords are not sent back as old input:** `new_password` and `new_password_confirmation` are kept out of the form input that a failed validation stores in the session, and out of logs, like the other password fields.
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
- **Validation rules check the value the handler receives:** A client could get past a rule by sending a second key, such as the field's own name next to its alias. Rules now follow the model's aliases. `Unique` and `Exists` look up the value after the model's own validators, bind UUID and date fields on Postgres, and check a wildcard path in batches (`Query.exists_each()`). `In`, `NotIn` and `RequiredIf` understand form values such as `"2"` and `"on"`, and wildcard rules see keys that were left out and items that a validator added.
- **Breaking: smaller validation changes:** A field that accepts `None` skips `In`, `Contains`, `Confirmed` and `Password` when it is `None`. `rules()` that return anything but `field(...)` rules raise `TypeError` instead of being ignored. Errors on a union field use the field's name, without the type. A `*` in `Precognition-Validate-Only` matches one whole path segment.
- **Breaking: rules on list items check at most 1,000 items:** A longer list under a rule such as `field("items.*.code", ...)` is a validation error, because the rules could keep the server busy. Declare `Field(max_length=...)` on every list in the path to allow more. Lists without such rules are not limited.
- **More secrets kept out of old input:** Now also `new_password`, `pydantic.SecretStr` fields, secret types behind a `type` alias or an `AliasPath`, and the `_confirmation` copy of every secret field, or the field that `Confirmed("...")` names, and spellings such as `newPassword`, which are now also never trimmed.
- **Precognition never runs the action:** A handler that uses plain `validate()` now stops there too. A handler that validates twice passes `final=False` to every call but the last. A `validate()` call inside a rule or `authorize()` never ends the request, and `precognitive=False` turns live validation off for one call. An error on a missing parent is reported for the nested field that was asked for.
- **Request input:** A list field accepts a single value from a form or query string. JSON bodies validate the same way whatever their whitespace, and may be arrays.
- **Pagination:** Cursor pages include rows with no value in the sort column, and work on joins and on time, interval, binary and enum columns. A bad cursor is a `400` (`InvalidCursorError`), and a very large page number gives an empty page, instead of a server error. Later pages use an index on the sort columns where the database can.
- **PostgreSQL comparisons with strings:** `where()`, `where_in()` and `where_between()` compare a string with a column of any type, such as `where("id", "5")` on a `bigint`, instead of failing.
- **OpenAPI matches the app:** The document now covers `validate_request()` and dataclass forms, documents file uploads as `multipart/form-data`, describes responses by the keys that are sent, and gives routes behind `Authenticate` the session cookie scheme instead of a bearer token. `openapi:export` uses the `OPENAPI_*` settings. The docs pages load pinned scripts with an integrity hash.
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

### Removed

- `karu.model`, `Options(morphs=...)`, `registrar.morphs()`, `App.morphs` and the `contract_model_*` contract tests. There is no replacement for relations to several kinds of model. `Factory.create()` no longer saves a class that SQLAlchemy does not map.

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

[0.2.2]: https://github.com/antosubash/karu/releases/tag/v0.2.2
[0.2.1]: https://github.com/antosubash/karu/releases/tag/v0.2.1
[0.1.0]: https://github.com/antosubash/karu/releases/tag/v0.1.0
[0.0.1]: https://github.com/antosubash/karu/releases/tag/v0.0.1
