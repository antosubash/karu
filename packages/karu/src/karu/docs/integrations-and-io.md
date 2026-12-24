# Integrations and I/O

## Storage (`karu.storage`)

Access disks through `app.storage` (`StorageManager`): `register(name, disk, default=False)`, `has(name)`, `names()`, `disk(name=None)`, `fake(name=None)`.

### Local Disk (`LocalDisk`)

Strictly confined to `root` using `dir_fd` + `O_NOFOLLOW` to prevent symlink escapes and path traversal:

```python
from karu.storage import LocalDisk, mount_storage_routes

disk = LocalDisk("storage/app/public", public=True, url_prefix="/storage")
```

Use `mount_storage_routes()` or `return await disk_file(..., request=request)` / `return await disk_download(..., request=request)` (both are async) to serve files safely. Every streamed file response sets:

- `Content-Security-Policy: sandbox; default-src 'none'` (`SANDBOX_CSP`)
- `X-Content-Type-Options: nosniff` (`NOSNIFF_VALUE`)
- `Accept-Ranges: bytes` (when size is known), quoted `ETag` (when metadata provides one), and `Last-Modified` (when metadata provides one).
- When `request` is supplied (automatic in `mount_storage_routes()`), `If-None-Match` returns `304 Not Modified` on `GET`/`HEAD` (and `412 Precondition Failed` on non-`GET`/`HEAD`), and `GET` `Range` / `If-Range` requests stream `206 Partial Content` via `disk.get_range(path, start, end)` (returning `400` on malformed ranges or `416` with `Content-Range: bytes */<size>` when unsatisfiable).
- Sanitized `Content-Disposition` via `safe_content_disposition(filename, *, disposition="attachment")` (when a `filename` is supplied; note `disposition=`, not `attachment=True`).

### S3 Disk (`S3Disk`)

Install `karu[storage]` (`obstore`) for AWS S3, RustFS, Cloudflare R2, or MinIO:

```python
from karu.storage import S3Config, S3Disk

s3 = S3Disk(
    S3Config(
        bucket="uploads",
        endpoint="http://127.0.0.1:9000",
        region="us-east-1",
        access_key_id=cfg.filesystems.s3_access_key,
        secret_access_key=cfg.filesystems.s3_secret_key,
        allow_http=True,
        force_path_style=True,  # set S3_FORCE_PATH_STYLE=true for MinIO/RustFS path-style URLs
    )
)
```

`S3Disk` imports `obstore` lazily so bare installs never require it.

> **S3 presigned download filenames:** `obstore.sign()` does not support `response-content-disposition` overrides, so `S3Disk.temporary_url(..., filename=...)` emits a `UserWarning` and ignores `filename`. Serve downloads that require a forced `Content-Disposition` filename through an authenticated route using `disk_download()`. `S3Disk.stat()` reads stored `Content-Type` metadata via `obstore.get_async(..., options={"head": True})`, falling back to `guess_content_type()` when absent.
>
> **Private `S3Disk` and `mount_storage_routes()`:** `mount_storage_routes()` requires `verify_signed_request()` for private disks (implemented by `LocalDisk` and `MemoryDisk`). Passing a private `S3Disk` (`public=False`) fails fast with `TypeError`; serve private S3 objects through explicit routes calling `disk_file()` / `disk_download()` or generate presigned URLs via `S3Disk.temporary_url()`.

### Signed Requests & Helpers

`karu.storage` also exports `MemoryDisk`, `Disk`, `Metadata`, `SignedRequest`, `VerifiedStorageSignature`, `STORAGE_URL_DOMAIN`, `DEFAULT_MAX_UPLOAD_BYTES`, `guess_content_type`, `normalize_prefix`, `normalize_storage_path`, and errors `StorageError`, `StorageForbiddenError`, `FileNotFoundOnDiskError`, `InvalidSignatureError`, `PathTraversalError`.

## HTTP Client (`karu.httpclient`)

Async `httpx`-backed fluent client (`app.http` or module-level facade functions):

```python
from karu import httpclient

resp = await (
    httpclient.base_url("https://api.example.com")
    .with_token("secret")
    .timeout(10.0)
    .retry(3)
    .get_json("/v1/status")
)
```

Exports:

- Types & errors: `Client`, `HttpResponse`, `HttpClientError`, `HttpConnectionError`.
- Configuration: `base_url`, `timeout`, `connect_timeout`, `retry`, `accept_json`, `as_json`, `as_form`, `as_multipart`, `attach`, `with_basic_auth`, `with_follow_redirects`, `with_header`, `with_headers`, `with_token`, `with_transport`, `with_url_parameters`.
- Redirects: **off by default** (as in `httpx`, so a 3xx comes back as-is and credentials are never forwarded to another host by surprise). `with_follow_redirects()` turns them on; `with_follow_redirects(False)` turns them off again. Cross-origin redirects drop the `Authorization` header (httpx behaviour). Before following redirects to user-supplied URLs, consider that a redirect can point at internal hosts.
- Verbs: `send`, `stream`, `get`, `get_json`, `post`, `post_json`, `put`, `put_json`, `patch`, `patch_json`, `delete`, `delete_json`, `head`, `options`.

> **Streaming & retries (`Client.stream()`):** `Client.stream()` honors configured retries while **opening** the stream (transient `429`/`5xx` and `TransportError` failures before headers are accepted), and never replays once response bytes start yielding. When proxying an upstream stream through `karu.web.stream()`, open and close the `Client` (or reuse an app-managed client such as `app.http`) and enter `async with client.stream(...)` **inside** the async generator rather than in the handler body — otherwise the upstream stream closes before response chunks are sent.

```python
from collections.abc import AsyncIterator
from karu import httpclient
from karu.web import Request, Response, stream


async def proxy_events(r: Request) -> Response:
    async def chunks() -> AsyncIterator[bytes]:
        client = httpclient.base_url("https://upstream.example").timeout(30.0)
        try:
            async with client.stream(
                "GET", "/events", headers={"X-Request-Id": r.request_id}
            ) as resp:
                async for chunk in resp.aiter_bytes():
                    yield chunk
        finally:
            await client.close()

    return stream(chunks(), media_type="text/event-stream")
```

## Subprocess Execution (`karu.process`)

Fluent async subprocess wrapper with timeouts and process-group cleanup (`PendingProcess`, `RunningProcess`, `Result`):

```python
from karu import process

result = await process.timeout(15.0).path("/srv/app").run(["git", "rev-parse", "HEAD"])
```

Top-level helpers in `karu.process`:

- Configuration: `path(cwd)`, `timeout(seconds)`, `idle_timeout(seconds)`, `env(mapping)`, `input(data)`, `quietly(flag=True)`, `on_stdout(cb)`, `on_stderr(cb)`.
- Execution: `run(args)`, `shell(cmd)`, `start(args)`, `start_shell(cmd)`, `pipe(steps_or_builder, *, input=None, stop_on_error=True)` (UTF-8 text chaining; binary stdout is decoded with UTF-8 replacement), `pool(tasks_or_builder)`.
- Types & errors: `OutputCallback`, `PendingProcess`, `RunningProcess`, `Pipe`, `PipeStep`, `Pool`, `PoolResults`, `Result`, `ProcessError`, `ProcessTimeoutError`. `ProcessTimeoutError` names the timeout and the command (`Process exceeded timeout of 0.5s. Command: sleep 30`); a failure inside `pool(...)` is prefixed with the step (`Pool step 'slow': ...`, also `exc.step`) and aborts `pool()` (other steps are cancelled and their results lost) — give each step its own `process.timeout(...)` and catch per step if you need partial results.

## Mail (`karu.mail`)

Access the per-app `Mailer` via `app.mail`. Build messages with `Email` or `Mailable`:

```python
from karu.mail import Email

await app.mail.send(
    Email().to("alice@example.com").subject("Welcome").text("Thanks for signing up.")
)
```

Use `Email.view(template, data)` to render an HTML body from `app.views` and `Email.text_view(template, data)` to render a plain-text body (templates ending in `.txt`, `.txt.jinja`, or `.txt.jinja2` automatically disable Jinja2 HTML autoescaping).

Transports exported by `karu.mail`:

- `LogTransport` (default; `MAIL_MAILER=log`)
- `DiscardTransport`
- `MemoryTransport`
- `SmtpTransport` (requires `karu[mail]` / `aiosmtplib`)
- `ResendTransport` (`RESEND_API_KEY`)
- `SESTransport` (AWS SES v2 `/v2/email/outbound-emails` signed with pure-stdlib AWS SigV4; `MAIL_MAILER=ses`, `AWS_SES_REGION`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`)

Queued mail & auth bridge:

- `PendingMail.queue()` / `Mailer.queue()` dispatches `SendMailJob` onto the app's queue.
- `make_password_reset_sender(mailer, subject="Reset Password", template=None)` plugs into `PasswordBroker.on_send_reset`.
- `make_verification_sender(mailer, ...)` plugs into email verification flows.
- Other exports: `Address`, `Attachment`, `Message`, `Transport`, `MailError`, `MailInterceptorFn`, `guard_header`.

## Feature Flags (`karu.feature`)

Scoped, per-`App` feature flags with `UnitScope`-isolated memoization (no global state):

```python
from karu import App, Options, feature

app = App(
    Options(
        features={
            "beta-ui": lambda user: user is not None and user.id % 2 == 0,
            "new-checkout": True,
        }
    )
)

# Inside an active UnitScope (request, job, command, or app.scope()):
if await feature.active("beta-ui", scope=current_user):
    ...
variant = await feature.for_scope(current_user).value("pricing-tier")
```

- **Stores:** defaults to zero-dependency `MemoryFeatureStore`; pass `Options(feature_store=DatabaseFeatureStore(db))` with `features_migration()` (or `await create_features_table(schema)`) for SQLite/PostgreSQL persistence.
- **Scopes:** accepts `None` (`__global__`), `FeatureScope` (`feature_scope_id()`), `str`, `int` (not `bool`), or `RouteKeyable`/model objects with `route_key()` or `.id`.
- **Operations:** `active`, `inactive`, `all_active`, `some_active`, `value`, `values`, `when`, `for_scope`, `activate`, `deactivate`, `forget`, `purge`, `flush_cache`, plus the built-in `feature:purge [names...]` console command and `Registrar.feature(name, resolver)` for packages.

## SMS (`karu.sms`)

Per-`App` SMS manager (`app.sms` / `karu.sms.send(...)`) configured via `Options(sms_driver=...)`:

```python
from karu import sms

phone = sms.normalize("(555) 123-4567", default_country_code="1")
await sms.send(phone, "Your verification code is 123456")
```

- **Types & helpers:** `SmsMessage(to, body, *, from_=None, metadata=...)`, `PendingSms`, `SmsReceipt`, `SmsDriver`, `SmsError`, `SmsManager` (with fluent `app.sms.to(phone).send(body)` and driver switching via `app.sms.use(driver)`), and E.164 normalization via `karu.sms.normalize(phone, *, default_country_code=None)`.
- **Drivers:** `LogSmsDriver` (default), `MemorySmsDriver`, `TwilioSmsDriver(account_sid, auth_token, from_number, ...)`, `VonageSmsDriver(api_key, api_secret, from_number, ...)`, `TelnyxSmsDriver(api_key, from_number="", *, messaging_profile_id=None, ...)` (`SMS_DRIVER=telnyx`, `TELNYX_API_KEY`, `TELNYX_MESSAGING_PROFILE_ID`).

## Slack (`karu.slack`)

Per-`App` JSON-only Slack messaging (`app.slack` / `karu.slack.send(...)`) configured via `Options(slack_driver=...)`:

```python
from karu import slack
from karu.slack import SlackMessage, divider_block, header_block, section_block

await slack.send(
    SlackMessage(
        text="Deploy finished",
        channel="#ops",
        blocks=(
            header_block("Release v1.2"),
            section_block("*All checks passed*"),
            divider_block(),
        ),
    )
)
```

- **Drivers:** `LogSlackDriver` (default), `MemorySlackDriver`, `WebhookSlackDriver(webhook_url, ...)`, `ApiSlackDriver(bot_token, default_channel=None, ...)`.
- **OAuth v2:** Build install URLs with `authorize_url(client_id, *, scopes, redirect_uri, state, user_scopes=None)` and exchange callback codes with `await install(client_id, client_secret, code, *, redirect_uri=None) -> SlackOAuthInstall`.
- **Interactive actions & webhook verification:** Route Block Kit actions with `SlackInteractionRouter` (`register(action_id, handler)`, `dispatch(interaction)`), `SlackInteraction`, `SlackAction`, and `SlackInteractionJob`. `VerifySlackSignature(signing_secret=None, *, tolerance=300.0)` middleware verifies `X-Slack-Signature` (`v0=<hmac-sha256>`) and `X-Slack-Request-Timestamp` with `hmac.compare_digest` and `karu.date.now()`, falling back to `app.config.slack.signing_secret` (`SLACK_SIGNING_SECRET`) when `signing_secret` is omitted, and failing closed with `401`.

## Notifications (`karu.notification`)

Multi-channel notifications (`app.notifications` / `karu.notification.send(...)`, `send_now(...)`):

```python
from karu import notification
from karu.mail import Email
from karu.notification import Notification, ShouldQueue


class OrderShipped(Notification, ShouldQueue):
    def __init__(self, order_id: int) -> None:
        self.order_id = order_id

    def via(self, notifiable: object) -> tuple[str, ...]:
        return ("mail", "database", "sms")

    def to_mail(self, notifiable: object) -> Email:
        return Email().subject(f"Order #{self.order_id} shipped").text("On its way!")

    def to_database(self, notifiable: object) -> dict[str, object]:
        return {"order_id": self.order_id}

    def to_sms(self, notifiable: object) -> str:
        return f"Order #{self.order_id} has shipped."
```

- **Built-in channels:** `mail`, `database` (lazy `karu.db`; pair with `notifications_migration()` or `create_notifications_table()`), `broadcast`, `sms`, `slack`.
- **Custom channels:** register via `Options(notification_channels={...})`, `Registrar.notification_channel(name, channel)`, or `app.notifications.register_channel(name, channel)`.
- **Queuing:** notifications inheriting `ShouldQueue` dispatch an allowlisted JSON `SendNotificationJob` via `karu.queue`; call `send_now()` to bypass queuing.

## Search (`karu.search`)

Per-`App` unified model and engine search (`app.search` / `karu.search`) configured via `Options(search_engine=..., searchable_models=...)` or `Registrar.searchable(...)`:

```python
from karu import App, Options, search
from karu.search import MemorySearchEngine

app = App(Options(search_engine=MemorySearchEngine()))

# Inside an active UnitScope:
await search.index({"id": "1", "title": "Async Python", "tag": "guide"}, index="articles")
result = await app.search.query("articles", "python").where("tag", "guide").facets("tag").get()
```

- **Protocol & Types:** `Searchable` (`searchable_as()`, `search_key()`, `to_searchable_array()`), `SearchEngine`, `SearchQuery`, `SearchHit`, `SearchResult`, `SearchError`, `SearchManager`, `SearchQueryBuilder`.
- **What gets indexed:** a model's document is what its `to_searchable_array()` returns, minus `model.hidden()` and `model.encrypted()` fields, which are dropped on every path (automatic sync, `search.index()` and `search:import`). Only the document's own keys are filtered, so choose fields explicitly when you nest related records. To index something derived from a private field, put it under another key. Plain mappings passed to `search.index()` are indexed as given.
- **What `search:import` loads:** the model's `all_searchable()` (or `all()`) classmethod if it has one, otherwise every row that is not soft-deleted, hydrated through `karu.model`. A registered class that does not implement `Searchable` and has no loader is refused.
- **Local & DB Engines:** `NullSearchEngine` (default), `MemorySearchEngine` (full-text token scoring, exact filters, sorting, pagination, facets, cosine vector similarity), `DatabaseSearchEngine` (lazy `karu.db`, `search_documents_migration()`, uses `Query.where_full_text()`), `PgVectorSearchEngine` (lazy `karu.db`, `pgvector_documents_migration()`, pluggable `embedder`, uses `Query.order_by_vector_distance()`).
- **External HTTP Engines:** `MeilisearchEngine(host, api_key=None, ...)`, `TypesenseEngine(host, api_key, ...)`, `TurbopufferEngine(api_key, region="gcp-us-central1", ...)` — all built on `karu.httpclient` with HTTPS enforcement and redacted `api_key`.
- **Sync suppression & CLI:** `with search.without_syncing_to_search():` (or `async with`) suppresses indexing in the active `UnitScope` only (zero global state). Built-in CLI commands: `search:import [index] [--chunk=<size>]`, `search:flush [index]`, `search:status`.
