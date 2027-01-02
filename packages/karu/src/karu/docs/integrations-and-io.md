# Integrations and I/O

## Storage (`karu.storage`)

Access disks through `app.storage` (`StorageManager`): `register(name, disk, default=False)`, `has(name)`, `names()`, `disk(name=None)`, `fake(name=None)`.

### Using a disk

```python
from karu.storage import store_upload
from karu.validation import UploadedFile


class Avatar(BaseModel):
    photo: UploadedFile


async def save_avatar(request: Request) -> Response:
    data = await request.validate(Avatar)
    path = await store_upload(data.photo, "avatars", disk="public")  # "avatars/3f9c….png"
    url = request.app.storage.disk("public").url(path)  # "/storage/avatars/3f9c….png"
    return json_response({"path": path, "url": url})
```

Keep the `path` in your database. `store_upload()` never uses the client's filename as the name, so uploads can't overwrite each other. The extension follows the content where Karu can tell the type. Otherwise the client's extension is kept only if it is a known harmless one, such as `.csv` or `.docx`, so HTML, SVG, scripts and unknown types are stored without one. Without `disk=` it uses the default disk. It doesn't limit the type or size: validate those with `FileRule` or `ImageRule`.

| Method | What it does |
|---|---|
| `await disk.put(path, data)`, `await disk.put_stream(path, chunks)` | Write `bytes` or `str`, or an async iterator of bytes. An existing file is replaced. |
| `await disk.get(path)`, `disk.get_stream(path)` | Read it whole, or in chunks with `async for`. |
| `await disk.exists(path)`, `await disk.stat(path)` | Whether it is there; its size, type and time. |
| `await disk.delete(path)` | Remove it. A missing file is no error. |
| `await disk.copy(src, dst)`, `await disk.move(src, dst)` | Copy or rename on the same disk. |
| `await disk.list(prefix)` | The paths under a prefix. |
| `disk.url(path)` | The plain URL, for a public disk. |
| `disk.temporary_url(path, expires_in)` | A signed link: `.url` of the result. |
| `disk.temporary_upload_url(path, expires_in)` | A signed `PUT` for the client to upload to. |

In a handler, `request.app.storage.disk()` is the default disk and `request.app.storage.disk("public")` a named one.

### Local Disk (`LocalDisk`)

Strictly confined to `root` using `dir_fd` + `O_NOFOLLOW` to prevent symlink escapes and path traversal:

```python
from karu.storage import LocalDisk, mount_storage_routes

disk = LocalDisk("storage/app/public", public=True, url_prefix="/storage")
```

- **Built-in disks:** `local` (private) and `public` both build URLs under `/storage`, without a host. A disk's URLs are answered only where it is mounted: apps made by `karu new`, other than with `--api`, mount `public` with `mount_storage_routes(router, "public")` in `app/routes/web.py`, and an older app adds that line itself. To mount both, give one its own path, such as `STORAGE_LOCAL_URL=/files` with `mount_storage_routes(router, "local", prefix="/files")`. For links in emails, set the full address, such as `STORAGE_PUBLIC_URL=https://example.com/storage`. The path in the setting and the `prefix=` of the mount must be the same, or startup fails for a private disk and warns for a public one (unless the setting is a full URL, which a CDN may map).
- **Nested roots:** by default `storage/app/public`, the root of `public`, is inside `storage/app`, the root of `local`. Keys under `public/` on the `local` disk are therefore the files of the `public` disk. Don't use them for private files, or set `STORAGE_LOCAL_ROOT` to a folder of its own.
- **Your own disks:** pass `encrypter=` so the disk can sign URLs. The name you register it under (or `name=`) is part of the signature, so a URL signed for one disk is refused by the other. A disk that you mount or sign with but don't register needs `name=` for this.
- **Content types:** a local disk has nowhere to keep the `content_type` given to `put()`, `put_stream()` or a signed upload, so it serves files by their extension. Use a key with the right extension.
- **Files and folders:** a key can't be both. Writing `docs` while `docs/a.txt` exists, or the other way around, raises `PathConflictError` (409). Deleting files leaves their folders behind, so a name that was a folder can't become a file.

Use `mount_storage_routes()` or `return await disk_file(..., request=request)` / `return await disk_download(..., request=request)` (both are async) to serve files safely. Every streamed file response sets:

- `Content-Security-Policy: sandbox; default-src 'none'` (`SANDBOX_CSP`)
- `X-Content-Type-Options: nosniff` (`NOSNIFF_VALUE`)
- `Accept-Ranges: bytes` (when size is known), quoted `ETag` (when metadata provides one), and `Last-Modified` (when metadata provides one).
- `Cache-Control: private, no-cache` for a disk that isn't public, so a CDN or proxy can't keep serving a file after its signed URL expired. Public files get `public, max-age=3600`; set `STORAGE_PUBLIC_CACHE_CONTROL` (or `cache_control=` of your own disk) to change it.
- `charset=utf-8` for `text/*` types that don't name a charset.
- When `request` is supplied (automatic in `mount_storage_routes()`), `If-None-Match` returns `304 Not Modified` on `GET`/`HEAD` (and `412 Precondition Failed` on non-`GET`/`HEAD`), and `GET` `Range` / `If-Range` requests stream `206 Partial Content` via `disk.get_stream(path, start=..., end=...)` (returning `400` on malformed ranges or `416` with `Content-Range: bytes */<size>` when unsatisfiable).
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

`S3Disk` imports `obstore` lazily so bare installs never require it. An `http://` endpoint needs `S3_ALLOW_HTTP=true`.

**The public disk in a bucket:** with `STORAGE_PUBLIC_DRIVER=s3`, `disk("public")` is an `S3Disk` on `S3_BUCKET`, under `S3_PUBLIC_PREFIX` (`public`), so code that uses the disk doesn't change. Set `STORAGE_PUBLIC_URL` to the CDN or public address of the bucket's root; the prefix is added to it. Karu sets no access rules: allow public reads of that prefix in the bucket or CDN. The `s3` disk uses the whole bucket, including that prefix, so keep private files out of it. Files that are already on local disk aren't copied.

> **S3 presigned download filenames:** `obstore.sign()` does not support `response-content-disposition` overrides, so `S3Disk.temporary_url(..., filename=...)` emits a `UserWarning` and ignores `filename`. Serve downloads that require a forced `Content-Disposition` filename through an authenticated route using `disk_download()`. `S3Disk.stat()` reads stored `Content-Type` metadata via `obstore.get_async(..., options={"head": True})`, falling back to `guess_content_type()` when absent.
>
> **S3 presigned uploads:** S3 accepts any `Content-Type` on a URL from `temporary_upload_url(content_type=...)`, because `obstore.sign()` doesn't sign headers. `LocalDisk` and `MemoryDisk` do refuse another type. When the type matters, check `(await disk.stat(path)).content_type` after the upload.
>
> **S3 ranges:** a `Range` download is read in 4 MiB parts. If the object is replaced in the meantime, the download breaks off instead of mixing two versions, and the client can start again.
>
> **S3 credentials:** With `access_key_id` and `secret_access_key` set, only those are used, plus `session_token` for temporary keys. Without them, `obstore` looks for credentials in the environment or the machine's role. Signing a URL can then make a network request, so use `await asyncio.to_thread(disk.temporary_url, path, expires_in)`.
>
> **Private `S3Disk` and `mount_storage_routes()`:** `mount_storage_routes()` requires `verify_signed_request()` for private disks (implemented by `LocalDisk` and `MemoryDisk`). Passing a private `S3Disk` (`public=False`) fails fast with `TypeError`; serve private S3 objects through explicit routes calling `disk_file()` / `disk_download()` or generate presigned URLs via `S3Disk.temporary_url()`.

### Signed Requests & Helpers

`karu.storage` also exports `MemoryDisk`, `Disk`, `Metadata`, `SignedRequest`, `VerifiedStorageSignature`, `STORAGE_URL_DOMAIN`, `DEFAULT_MAX_UPLOAD_BYTES`, `guess_content_type`, `normalize_prefix`, `normalize_storage_path`, and errors `StorageError`, `StorageForbiddenError`, `FileNotFoundOnDiskError`, `PathConflictError`, `InvalidSignatureError`, `PathTraversalError`.

## HTTP Client (`karu.httpclient`)

Async `httpx2`-backed fluent client (`app.http` or module-level facade functions):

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
- Configuration: `base_url`, `timeout`, `connect_timeout`, `retry`, `public_only`, `accept_json`, `as_json`, `as_form`, `as_multipart`, `attach`, `with_basic_auth`, `with_follow_redirects`, `with_header`, `with_headers`, `with_token`, `with_transport`, `with_url_parameters`.
- URL parameters: `with_url_parameters(id=value)` fills in `/users/{id}`, percent-encoded. A value that makes a whole path segment empty, `.` or `..` raises `ValueError`, because it would address another path.
- Response size: `max_response_bytes(limit)` raises `HttpClientError` for a longer response, counted after decompression. The bodies of redirects that are followed count one by one.
- Redirects: **off by default** (as in `httpx2`, so a 3xx comes back as-is and credentials are never forwarded to another host by surprise). `with_follow_redirects()` turns them on; `with_follow_redirects(False)` turns them off again. Redirects to another host drop the `Authorization` and `Cookie` headers (httpx2 behaviour), but send other headers on, such as an `X-Api-Key`. For URLs that users supply, use `public_only()` as below.
- Verbs: `send`, `stream`, `get`, `get_json`, `post`, `post_json`, `put`, `put_json`, `patch`, `patch_json`, `delete`, `delete_json`, `head`, `options`.
- **`HttpResponse`:** exposes `status_code`, `text`, `json()`, and `header(name, default="")`, plus the `bool` **properties** (not methods) `successful` (2xx), `ok` (`200`), `failed` (4xx/5xx), `client_error` (4xx), and `server_error` (5xx).

> **Streaming & retries (`Client.stream()`):** `Client.stream()` honors configured retries while **opening** the stream (transient `429`/`5xx` and `TransportError` failures before headers are accepted), and never replays once response bytes start yielding. When proxying an upstream stream through `karu.web.stream()`, open and close the `Client` (or reuse an app-managed client such as `app.http`) and enter `async with client.stream(...)` **inside** the async generator rather than in the handler body — otherwise the upstream stream closes before response chunks are sent.

```python
from collections.abc import AsyncIterator
from karu import httpclient
from karu.web import Request, Response, stream


async def proxy_events(request: Request) -> Response:
    async def chunks() -> AsyncIterator[bytes]:
        client = httpclient.base_url("https://upstream.example").timeout(30.0)
        try:
            async with client.stream(
                "GET", "/events", headers={"X-Request-Id": request.request_id}
            ) as resp:
                async for chunk in resp.aiter_bytes():
                    yield chunk
        finally:
            await client.close()

    return stream(chunks(), media_type="text/event-stream")
```

**Retries.** `retry(3)` repeats `GET`, `HEAD`, `OPTIONS`, `PUT` and `DELETE` requests. A `POST` or `PATCH` may have taken effect before it failed, so it is sent once and Karu raises `HttpRetryWarning`. Pass `retry(3, allow_non_idempotent=True)` when the receiver can take the same request twice, for example because you send an idempotency key, or `allow_non_idempotent=False` to keep sending it once without the warning.

### URLs that users supply

When users register the URL, such as a webhook address, it can point at your own network: at `localhost`, a database, or your cloud provider's metadata service. `public_only()` returns a client that refuses every connection to an address that is not on the public internet:

```python
import asyncio

from karu import httpclient

hooks = httpclient.public_only().timeout(10.0).max_response_bytes(64_000)
try:
    async with asyncio.timeout(20):
        await hooks.post(url, json=payload)
except httpclient.BlockedAddressError:
    ...  # permanent: disable the webhook rather than retry it
except TimeoutError:
    ...
```

The check is made as each connection is opened, on the addresses that are then dialled. So it holds for redirects and for a name whose DNS answer changes, and one private address among a name's answers refuses the name. In local development, allow your own receiver with `public_only(allow=["127.0.0.0/8"])`, taken from a setting that production doesn't have.

Many webhook addresses are secrets themselves. `httpx2` logs the address of every request at INFO, and `public_only(hide_urls=True)` keeps the path and query out of that. Such a client can't follow redirects.

Know its limits:

- `timeout()` limits each wait for the server, not the whole request, so a server that sends a little at a time can keep it open for long. Put `asyncio.timeout()` around it, as above. A client opens at most 100 connections, and later requests wait for a free one until their `timeout()`.
- Your own public addresses are still reachable, on any port. Keep firewall rules on outgoing traffic as a second layer.
- It connects directly and ignores `HTTP_PROXY`. Where all traffic has to go through a proxy, make the proxy enforce the rule.
- It works on this client only, not on your own `httpx2` clients, and can't be combined with `with_transport()`.
- Don't show a connection error to the person who supplied the URL: it tells them what exists.
- Build the client once, reuse it, and `close()` it when the app shuts down. It has its own connections, so closing it leaves those of `app.http` open.

### Signed webhooks

To let a receiver check that a webhook came from your app, install `karu[webhooks]` and sign it with [`standardwebhooks`](https://pypi.org/project/standardwebhooks/). Sign the exact bytes that you send, so pass them as `content=`, not `json=`:

```python
from uuid import uuid4

from standardwebhooks import Webhook

from karu import dates, httpclient, jsonlib


hooks = httpclient.public_only()  # users supply the URL: see above


async def deliver(url: str, secret: str, payload: dict[str, object]) -> None:
    message_id, now = f"msg_{uuid4().hex}", dates.now()
    body = jsonlib.dumps_bytes(payload)
    headers = {
        "content-type": "application/json",
        "webhook-id": message_id,
        "webhook-timestamp": str(int(now.timestamp())),
        "webhook-signature": Webhook(secret).sign(message_id, now, body),
    }
    response = await hooks.post(url, content=body, headers=headers)
    response.ensure_successful()
```

A secret is `whsec_` followed by base64, such as `"whsec_" + base64.b64encode(secrets.token_bytes(32)).decode()`. Store it encrypted, one for each receiver. To check an incoming webhook, pass the raw body and the headers to `Webhook(secret).verify(body, headers)`, which raises `WebhookVerificationError` for a wrong signature or a timestamp more than five minutes old or ahead. A retried delivery should keep its `webhook-id`, so that the receiver can ignore a repeat: take it as an argument of your job.

## Subprocess Execution (`karu.process`)

Fluent async subprocess wrapper with timeouts and process-group cleanup (`PendingProcess`, `RunningProcess`, `Result`):

```python
from karu import process

result = await process.timeout(15.0).path("/srv/app").run(["git", "rev-parse", "HEAD"])
```

Top-level helpers in `karu.process`:

- Configuration: `path(cwd)`, `timeout(seconds)`, `idle_timeout(seconds)` (both also cover background children that keep the output open), `env(mapping)`, `input(data)`, `quietly(flag=True)`, `on_stdout(cb)`, `on_stderr(cb)`.
- Execution: `run(args)`, `shell(cmd)`, `start(args)`, `start_shell(cmd)`, `pipe(steps_or_builder, *, input=None, stop_on_error=True)` (UTF-8 text chaining; binary stdout is decoded with UTF-8 replacement), `pool(tasks_or_builder)`.
- Types & errors: `OutputCallback`, `PendingProcess`, `RunningProcess`, `Pipe`, `PipeStep`, `Pool`, `PoolResults`, `Result`, `ProcessError`, `ProcessTimeoutError`. A timeout also covers a background child that keeps the output open after the command itself has ended, and an error raised by an output callback stops the process. `ProcessTimeoutError` names the timeout and the command (`Process exceeded timeout of 0.5s. Command: sleep 30`); a failure inside `pool(...)` is prefixed with the step (`Pool step 'slow': ...`, also `exc.step`) and aborts `pool()` (other steps are cancelled and their results lost) — give each step its own `process.timeout(...)` and catch per step if you need partial results.

## Mail (`karu.mail`)

Access the per-app `Mailer` via `app.mail`. Build messages with `Email` or `Mailable`:

```python
from karu.mail import Email

await app.mail.send(
    Email().to("alice@example.com").subject("Welcome").text("Thanks for signing up.")
)
```

Use `Email.view(template, data)` to render an HTML body from `app.views` and `Email.text_view(template, data)` to render a plain-text body (templates ending in `.txt`, `.txt.jinja`, or `.txt.jinja2` automatically disable Jinja2 HTML autoescaping).

`branded_html(title, content)` puts `content` in a card. Its top has your brand's name, on a dark shade of the accent. It uses the light colors of the brand and the current language and direction. Plain strings are escaped; pass `Markup` for HTML.

`notice_html(title, intro, outro, button=..., url=...)` returns a whole mail with a button, as Karu's own verification and reset mails have. It escapes its texts, and also takes `brand=` and `link_hint=`, the line above the plain address.

Transports exported by `karu.mail`:

- `LogTransport` (default; `MAIL_MAILER=log`) sends nothing. It logs the sender, recipients and subject. With `APP_ENV=local` it also prints the message body to stderr, so that you can open verification and password reset links while you develop. Under any other environment the body is never written. For queued mail, look at the output of `queue:work`.
- `DiscardTransport`
- `MemoryTransport`
- `SmtpTransport` (requires `karu[mail]` / `aiosmtplib`). It upgrades with STARTTLS by default; `MAIL_USE_TLS=true` connects with TLS from the start instead (usually port 465).

Each `Address` holds one valid mailbox, and `Email.header()` refuses headers that the message builds itself (`Subject`, `Bcc`, `Content-Type`, …). `Date` and `Message-ID` are added unless you set them.

To deliver through a provider that has no SMTP endpoint, implement `Transport` (one async `send(message)` method) and register it with `Options(mailers={...})` or `Registrar.mailer(name, transport)`.

Queued mail & auth bridge:

- `PendingMail.queue()` / `Mailer.queue()` dispatches `SendMailJob` onto the app's queue.
- `make_password_reset_sender(mailer, subject=None, template=None, queue=False)` plugs into `PasswordBroker.on_send_reset`. Pass `queue=True` to send the mail from a queue worker (`QUEUE_DRIVER=sync` still sends it during the request). The mail has a plain text and an HTML version with the name and light colors of your `Brand`; `template=` names a view of your own for the HTML. Many mail apps only know colors written as `#rgb` or `#rrggbb`. If `accent` or `on_accent` is written in another way, the button gets Karu's own colors. The same goes for `bg`, `surface`, `border`, `ink` and `ink_muted` together. A queued mail is stored with its link, so protect the queue's tables like passwords.
- `make_verification_sender(mailer, ...)`, with the same options, plugs into `send_verification_email()`.
- Other exports: `Address`, `Attachment`, `Message`, `Transport`, `MailError`, `MailInterceptorFn`, `guard_header`, `branded_html`, `notice_html`.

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
- **Scopes:** accepts `None` (`__global__`), `FeatureScope` (`feature_scope_id()`), `str`, `int` (not `bool`), or `RouteKeyable`/model objects with `route_key()` or `.id`. A model's scope is its class name and key (`Account:5`), so give two classes with the same name their own `feature_scope_id()`.
- **First check:** the resolver's result is stored as JSON and returned in that form. If another check or an `activate()` stores a value while the resolver runs, that value wins.
- **Callbacks:** `when()` passes the value to `when_active`, and `RequireFeature` passes the feature names to `on_inactive`, only if the callback has a parameter without a default for it.
- **Operations:** `active`, `inactive`, `all_active`, `some_active`, `value`, `values`, `when`, `for_scope`, `for_everyone`, `activate`, `deactivate`, `forget`, `purge`, `flush_cache`, plus the built-in `feature:purge [names...]` console command and `Registrar.feature(name, resolver)` for packages.
- **Everyone at once:** when a rollout is finished, `await feature.for_everyone().activate("new-checkout")` (optionally with a `value`), `.deactivate(name)` or `.forget(name)` changes every scope with a stored value and returns how many. `activate` and `deactivate` skip scopes that were never checked, which still run the resolver, so update the resolver too.
- **Overrides:** `await feature.override("search", False)` switches a flag for every check until `await feature.clear_override("search")`, for example in an incident. It wins over the resolver, a `Rollout` and every stored value, for visitors and new scopes too, and changes none of them. Only a flag that the app defines can have one, and `feature.overrides()` lists them. From the command line, `feature:override search off` and `feature:reset search` do the same. Processes only share them through a shared store, `FEATURE_STORE=database`. `purge()` removes them too, `for_everyone().forget()` doesn't.
- **Your own store:** a custom `FeatureStore` needs `get`, `set`, `add` (store only if absent, and say whether it did), `update_all`, `delete`, `purge` and `stored_names`, and may have `get_many` to answer a check with one read instead of two; check it with `contract_feature_store`.

### Rollouts

`Rollout(percent)` turns a flag on for a share of scopes, such as users: `features={"redesign": Rollout(10)}`. A scope keeps its answer between requests, raising the percentage only adds scopes, and nothing is written to the store. A check without a scope is off (and logged) unless the percentage is 100. `activate()` still decides for one scope, but `for_everyone()` only reaches scopes with a stored value: to switch a rollout off, set it to `Rollout(0)` or use `feature.override()`. Call a `Rollout` inside a resolver with your own `salt`: `Rollout(10, salt="redesign")(scope)`.

### Visitors who aren't signed in

Add `IdentifyVisitor()` to the `web` stack after `EncryptCookies()` and use `visitor(request)` as the scope. It works with `RequireFeature(..., scope=visitor)` too:

```python
from karu import Options
from karu.feature import IdentifyVisitor, Rollout, active, visitor
from karu.middleware import MiddlewareStacks
from karu.session import EncryptCookies
from karu.web import Request, Response, json_response


def stacks(s: MiddlewareStacks) -> None:
    s.web.append(EncryptCookies(), IdentifyVisitor())


async def home(request: Request) -> Response:
    return json_response({"redesign": await active("redesign", scope=visitor(request))})


options = Options(middleware=stacks, features={"redesign": Rollout(10)})
```

The `karu_visitor` cookie is only set when `visitor()` is called, and those responses are marked `private`, so a shared cache never serves one visitor's variant to another. A `bool` or `Rollout` flag stores nothing for visitors, so `for_everyone()` can't switch it off for them: use `feature.override()` or change the definition. Call `visitor()` in the handler, or in middleware placed after `IdentifyVisitor()`: a call from a stream or from middleware further out raises, because the response can no longer be marked private. A resolver function still stores its answer per visitor, including one row for each request that arrives without the cookie, as from crawlers: prefer `Rollout` for public pages, and remove finished flags with `feature:purge`.

A cookie that your own JavaScript or a CDN sets arrives as missing while `EncryptCookies` is in the stack; list its name in `EncryptCookies(except_=[...])` to read it.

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
        return ("mail", "database")

    def to_mail(self, notifiable: object) -> Email:
        return Email().subject(f"Order #{self.order_id} shipped").text("On its way!")

    def to_database(self, notifiable: object) -> dict[str, object]:
        return {"order_id": self.order_id}
```

- **Built-in channels:** `mail`, `database` (lazy `karu.db`; `make:notification` adds the migration of its table, or run `make:migration create_notifications_table`), `broadcast`, `push` (see [below](#push-notifications)).
- **Custom channels:** register via `Options(notification_channels={...})`, `Registrar.notification_channel(name, channel)`, or `app.notifications.register_channel(name, channel)`. A channel needs an async `send(notifiable, notification)`; add `prepare_queued(notifiable, notification)`, returning a JSON-safe dict, and `send_queued(payload)` to support `ShouldQueue`. Use this for text messages, chat, and other services.
- **Queuing:** notifications inheriting `ShouldQueue` dispatch an allowlisted JSON `SendNotificationJob` via `karu.queue`; call `send_now()` to bypass queuing.

### Reading database notifications

`app.notifications.inbox(user)` reads what the `database` channel stored for one recipient. No method on it reaches another recipient's rows, so ids from a request are safe to pass in.

```python
inbox = app.notifications.inbox(user)
latest = await inbox.get(limit=20)  # newest first, each with .id, .type, .data and .read_at
unread = await inbox.get(unread=True)
badge = await inbox.count(unread=True)
await inbox.mark_as_read(*[n.id for n in unread])
await inbox.mark_all_as_read()
await inbox.delete(latest[0].id)
```

`.type` is the notification's class path, unless it overrides `database_type()`.

### Broadcast notifications

The `broadcast` channel publishes `to_broadcast(notifiable)` as the event's data. The event name is the class name, unless you override `broadcast_as()`. The channel is `private-users.{id}`, unless `route_notification_for("broadcast")` returns another one. Private channels refuse everyone until you register an authorizer:

```python
from karu import auth


def own_channel(requester: object, id: str) -> bool:
    user = auth.user()
    return user is not None and str(user.id) == id


app.reverb.authorize("private-users.{id}", own_channel)  # or r.channel(...) in a package
```

### Push notifications

The `push` channel shows a notification on the devices of a user, also when your app is closed. [Installable Apps](pwa.md#push-notifications) explains how to turn it on and how people subscribe.

```python
from karu.notification import Notification, PushAction, PushMessage, ShouldQueue


class ChatMessage(Notification, ShouldQueue):
    def __init__(self, chat_id: int, author: str, text: str, unread: int) -> None:
        self.chat_id, self.author, self.text, self.unread = chat_id, author, text, unread

    def via(self, notifiable: object) -> tuple[str, ...]:
        return ("push",)

    def to_push(self, notifiable: object) -> PushMessage:
        return PushMessage(
            self.author,
            body=self.text[:200],
            url=f"/chats/{self.chat_id}",
            tag=f"chat-{self.chat_id}",
            badge=self.unread,
            actions=(PushAction("Mute", f"/chats/{self.chat_id}/mute"),),
        )
```

- `url` is a page of your app: a path, or an address that starts with `APP_URL`. A click only opens it, so let that page ask before it changes something.
- A message with the `tag` of an earlier one takes its place. `badge` is the number on the app's icon, and 0 takes it away.
- `ttl` (a day by default) is how many seconds a push service keeps the message for a device that is off. `urgency` is `"very-low"`, `"low"`, `"normal"` or `"high"`: phones that save power hold back what isn't high.
- A message has room for about 3,900 bytes. A longer one raises a `NotificationError`.
- Send it with `ShouldQueue`. When a push service is busy or down, the queue tries again for the devices that didn't get the message, and only for those. Sent directly, a failure is only logged. Devices that no longer exist are deleted.
- A user without a device gets nothing, and that is no error. For another kind of notifiable, such as a team, return a user from `route_notification_for("push")`.

## Search (`karu.search`)

Per-`App` unified model and engine search (`app.search` / `karu.search`) configured via `Options(search_engine=..., searchable_models=...)` or `Registrar.searchable(...)`:

```python
from karu import App, Options, search
from karu.search import DatabaseSearchEngine, MemorySearchEngine

app = App(Options(search_engine=MemorySearchEngine()))
# Or with SQLite/PostgreSQL and automatic model syncing:
# Options(search_engine=DatabaseSearchEngine(), searchable_models=(Article,))

# Inside an active UnitScope:
await search.index({"id": "1", "title": "Async Python", "tag": "guide"}, index="articles")
result = await app.search.query("articles", "python").where("tag", "guide").facets("tag").get()
```

- **Protocol & Types:** `Searchable` (`searchable_as()`, `search_key()`, `to_searchable_array()`), `SearchEngine`, `SearchQuery`, `SearchHit`, `SearchResult`, `SearchError`, `SearchManager`, `SearchQueryBuilder`.
- **Making a model searchable:** list it in `searchable_models` and give it the three `Searchable` methods. `searchable_as()` is a classmethod that names the index, and each index holds one model; startup refuses anything else. `search_key()` is the id a document is stored and removed under, and it replaces an `id` in the document. It must never change, or the old document stays behind; the primary key is the usual choice. Sorting by `id` compares text, so sort by another field for numeric order.
- **What gets indexed:** a model's document is what its `to_searchable_array()` returns, minus hidden and encrypted fields, which are dropped on every path (automatic sync, `search.index()` and `search:import`). Only the document's own keys are filtered, so choose fields explicitly when you nest related records. To index something derived from a private field, put it under another key. Plain mappings passed to `search.index()` keep all their fields. Documents and filters are stored and compared as JSON: a `Decimal` becomes a number (a fraction keeps about 15 digits), and a `UUID` or `datetime` becomes text (in UTC if it has a time zone), so you can filter with the Python value. NaN and infinity become null, and are refused in filters.
- **Filters:** `where(field, value)` keeps the documents whose field equals the value, or whose list contains it. Each field can have one condition. A second `where()` on the same field with another value raises `ValueError`, so the first condition always holds. The same value again is fine. Name the fields that a request may filter by, instead of taking any.
- **What `search:import` loads:** the model's `all_searchable()` (or `all()`) classmethod if it has one, otherwise every row that is not soft-deleted, as model objects, read `--chunk` rows at a time. A loader can be an async generator, to avoid holding all records in memory. A registered class that does not implement `Searchable` and has no loader is refused.
- **Automatic sync:** creating, updating, deleting or restoring a registered model updates its index after the transaction commits. The row is saved by then, so an engine error is reported to the error reporter and doesn't fail the write. With `SEARCH_QUEUE=<queue name>`, a job reads the row again from the app's default database and indexes what it finds, so late or repeated jobs can't bring back old data. Records saved in another database are indexed right away, without the queue. Register every model class you want synced. A subclass is indexed as each of its parents that is registered, without the subclass's own search methods, so mark private fields as hidden on the registered class. A subclass with a table of its own (concrete inheritance) has to be registered itself.
- **Related records:** name the relations that `to_searchable_array()` reads, and a change to one of those records indexes the model again:

  ```python
  class Article(Base):
      __search_relations__: ClassVar = ("translations", "author", "tags", "comments.author")
  ```

  A sync and `search:import` load the named relations, whatever their `lazy=` is (a model's own `all_searchable()` or `all()` loader has to load them itself). Any saved change to a related record indexes every model that reaches it, so for one that many share, such as an author, set `SEARCH_QUEUE`: the work then runs in jobs of 20 records instead of in the request. A name that isn't a relation stops startup. Only changes that a session saves are seen, as for model events: not bulk `update()` or `delete()` statements, nor rows that the database changes itself, as with `ON DELETE CASCADE`. A relation that you don't name is neither watched nor loaded, so give it `relationship(lazy="selectin")` if the document reads it.
- **Fields that text doesn't match:** every text and number of a document is searched. List fields that are only there to filter or sort by in `__search_filter_only__`, such as `("status", "locale")`, so that a search for "published" doesn't find every published record. Each name must be a key of `to_searchable_array()`. Run `search:import` after changing it.
- **Engines** (`SEARCH_DRIVER`, or `Options(search_engine=...)` to pass arguments):
  - `NullSearchEngine` (`null`, the default) stores and finds nothing.
  - `MemorySearchEngine` (`memory`) keeps documents in the process, for tests and development.
  - `DatabaseSearchEngine` (`database`) uses your own database. Add `search_documents_migration()` to your migrations, directly in the `MIGRATIONS` tuple: in a module of its own under `app/database/migrations/`, the migration has to be named after the file. Text search uses PostgreSQL's full-text search with an index, or `LIKE` on SQLite. For another language pass the same `language="german"` to the migration and the engine. Only the first 200,000 characters of a document are searched.
  - `PgVectorSearchEngine` (`pgvector`) ranks by similarity (or pre-filtered Reciprocal Rank Fusion via `.hybrid()`) on PostgreSQL. Add `pgvector_documents_migration(dimensions=..., index="hnsw", metric="cosine")` (supports `"none"`, `"hnsw"`, or `"ivfflat"` up to 2,000 dimensions on `vector` columns), which also enables the `vector` extension; the database user needs permission for that if it isn't enabled yet. Each document needs an `embedding`, or pass `embed_documents` (batched, e.g. `ai.batch_embedder()`) / `embedder` (single, e.g. `ai.embedder()`) and optional `dimensions=` for fast dimension validation. A query with only text is embedded too. In default mode, a query with both text and a `vector` returns the documents that contain the text, closest first; in `hybrid` mode (`SearchQuery(..., mode="hybrid")` / `.hybrid()`), pre-filtered lexical and vector ranks are fused via RRF. Without either, it lists every document, as the other engines do. Hits don't include the embedding.
- **Order of results:** best match first, with its `score` (higher is better), unless the query has an `order_by`. Scores of different engines can't be compared.
- **Your own engine:** implement `SearchEngine`, store documents as `to_json_document()` returns them so that filters match, and pass it as `Options(search_engine=...)`.
- **Sync suppression & CLI:** `with search.without_syncing_to_search():` (or `async with`) suppresses indexing in the current unit of work, such as a request or job. Queue jobs and background work started inside the block still sync. Built-in CLI commands: `search:import [index] [--chunk=<size>]`, `search:flush [index]`, `search:status`.
