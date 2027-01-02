# Validation and Security

## Validation (`karu.validation`)

Karu wraps Pydantic v2 with async rule evaluation, inline field rules, secret scrubbing, and Precognition support:

```python
from pydantic import BaseModel
from karu.validation import Unique, field, validate_request
from karu.web import Request


class CreateUser(BaseModel):
    email: str
    name: str


async def store(request: Request):
    data = await validate_request(
        request,
        CreateUser,
        field("email", Unique("users", "email")),
    )
    ...
```

Key exports in `karu.validation`:

- Core: `validate(cls, data, *inline_rules, bag="default", ...)`, `validate_request(request, cls, *inline_rules, bag="default", query_only=False, final=True)`, `ValidationError`, `can_use_raw_json_fast_path`.
- On requests: `await request.validate(cls, *inline_rules, bag="default")` (body) and `await request.validate_query(cls, *inline_rules, bag="default")` (query string) wrap `validate_request`. There are no `validate_into` / `query_into` helpers.
- Rule framework: `Rule`, `FieldRule`, `ValidationContext`, `field`, `Custom`, `FieldError`.
- Built-in rules: `Email`, `Unique`, `Exists`, `Password`, `CurrentPassword`, `Confirmed`, `Contains`, `Distinct`, `In`, `NotIn`, `MinLen`, `MaxLen`, `RequiredIf`, `RequiredWithout`.
- File & image rules: `FileRule`, `ImageRule`, `sniff_mime`, `UploadFile` (Starlette's class, re-exported), `UploadedFile` (Pydantic field type for uploads).
- Secret scrubbing: `DEFAULT_DONT_FLASH`, `model_dont_flash`, `scrub_old_input`. Old input never contains password fields, fields with a secret type (`SecretStr`, `Encrypted`, `pydantic.SecretStr`, ...), names in the model's `dont_flash`, or the `<name>_confirmation` copy of any of them. Use `SecretStr` for Pydantic request/response schemas and `Encrypted[T]` for ORM/domain values encrypted at rest (for example, `orm.EncryptedText(Encrypted)`). A handler that raises `ValidationError` itself passes the values to show again: `ValidationError({"email": [message]}, old_input={"email": form.email})`.
- Precognition: `HandlePrecognition`, `PrecognitionShortCircuit`, `is_precognition_request`, `parse_validate_only`, `filter_precognition_errors`, `precognition_success_response`.

> **Omitted vs explicit `null`:** Declare the field as `nickname: str | MISSING | None = MISSING`, with `MISSING` from `pydantic`. An omitted key leaves `form.nickname is MISSING`, and `db.values()` and the JSON encoder skip it. Compare with `is`, because `bool(MISSING)` is true.
>
> **Email validation (`karu.validation.Email` vs `pydantic.EmailStr`):** Use Karu's built-in `karu.validation.Email()` rule (`field("email", Email())`; pass `allow_local=True` to accept single-label domains like `localhost`) with no extra dependency needed. Karu installs `pydantic` without `[email]`, so `pydantic.EmailStr` requires `uv add email-validator`.
>
> **`Password` rule usage:** `Password` wraps a `karu.hash.PasswordRule` instance (not `min=` keyword arguments), e.g. `field("password", Password(PasswordRule().min(8)))`.

### How validation runs

1. **Phase 0 — `authorize()`**: if the model defines `authorize(cls, request) -> bool` (sync or async classmethod/staticmethod; `validate_request` / `request.validate` only), returning `False` raises `ForbiddenError` (403). It must return a real `bool`.
2. **Phase 1 — Pydantic**: the model is validated (raw JSON bytes go straight to `validate_json()` when possible). Errors are keyed by dotted location (`lines.1.amount`), with the key the client sent when the field has an alias.
3. **Phase 2 — Karu rules**: rules from the model's `rules()` hook plus inline `field(...)` rules run for every concrete path (`"items.*.code"` expands over lists/dicts, and also checks items that a validator built from other input). `Confirmed` always compares what the client sent. The rules run in Python for each item, so a `*` stands for at most 1,000 items, and a longer list is an error. To allow more, declare it with `Field(max_length=5000)` on every list in the path. Rules are skipped for paths (and their children) that already failed Phase 1. A rule may name a field by its own name or its alias. `rules()` must return `field(...)` rules; anything else raises `TypeError`.

`Unique` and `Exists` take a table name or a model class: `Unique(User, ignore=user)`. With a class, `column` and the keys of `where` are the model's field names, and `column` is the name of the validated field unless you pass it: `field("assignee_id", Exists(User, column="id"))`. Soft-deleted rows count, because a unique index in the database counts them too. For a subclass that shares a table, `Exists` wants a row of that class, and `Unique` looks at all rows of the table. To leave them out, add `where={"deleted_at": None}`. For a model with [`orm.TenantOwned`](models-and-factories.md#rows-of-separate-tenants), both look only at the rows of the current tenant. If a value must be unique among all of them, also pass the table: `Unique("projects", "slug")`.

A field that accepts `None` skips `Email`, `In`, `Contains`, `Confirmed`, `Password`, `Unique`, `Exists` and the file rules when its value is `None`. `RequiredIf`, `RequiredWithout` and `CurrentPassword` still run. In `RequiredIf("items.*.type", "gift")`, `*` means the same item as in the rule's own path.

Query strings and forms repeat a key for each item, so a list field also accepts a single value there. JSON must send a list.

Model hooks (all optional, plain methods/classmethods returning data):

```python
class CreateBooking(BaseModel):
    practitioner_id: int
    starts_at: datetime

    @classmethod
    def authorize(cls, request: Request) -> bool:  # Phase 0
        return request.user() is not None

    @classmethod
    def rules(cls) -> list[FieldRule]:  # merged before inline rules
        return [field("practitioner_id", Exists("practitioners", "id"))]

    @classmethod
    def messages(cls) -> dict[str, str]:  # overrides Pydantic messages
        return {"starts_at.datetime_parsing": "Pick a valid :attribute.", "missing": "Required."}

    @classmethod
    def labels(cls) -> dict[str, str]:  # ":attribute" replacement / prefix
        return {"starts_at": "start time"}
```

`messages()` keys are tried in order `"<field path>.<pydantic error type>"`, `"<field path>"`, then `"<pydantic error type>"` (e.g. `missing`, `int_parsing`, `string_too_short`); `:attribute` is replaced by the `labels()` entry, or else the path with spaces for underscores (`first name`). They apply to Phase 1 (Pydantic) errors; Phase 2 rules supply their own messages (most built-ins accept `message=`).

A field that is missing, or empty where a value is needed, says `The {field} field is required.`. A value that isn't a number, true or false, a date or time, text, a list, a UUID or an object says which of these it must be, such as `The due on field must be a date.` or `The quantity field must be a whole number.`. Pydantic's other standard messages say `The {field} field: {message}`, such as `The unit price field: Input should be greater than 0`. `{field}` is the `labels()` entry, or else the path with spaces for underscores. Translate those sentences to translate the messages. The text of your own `ValueError`, and of types that word their own errors such as Pydantic's email and IP address types, is shown as written unless the field has a label. A `messages()` entry for the field or the error type still wins.

**Blank fields.** A browser sends every field of a form, so one that was not filled in arrives as `""`, which `ConvertEmptyStrings` turns into `None`. A field that accepts `None`, such as `str | None = None`, gets `None`. In `request.validate()`, a field that refuses `None` and has a default gets the default: `slug: str = ""` receives `""`, and counts as sent, while `count: int = 1` is read as left out and becomes `1`. A field without a default, or one that defaults to `MISSING`, is required. So is a blank field of a model that is one of several in a union, such as `Cat | Dog`; declare it `str | None = None` there. A `null` that a JSON client sends is not a blank field.

**Dates and times.** `<input type="datetime-local">` sends the time that a clock shows, such as `2026-05-01T09:00`, without a time zone. In `request.validate()` and `validate_query()`, a form, a query string, an Inertia visit and a Precognition request are read in `APP_TIMEZONE`, so a `datetime` field arrives with a zone and can be saved. On an API route, and for JSON that is none of those, such as your own `fetch()`, the client has to name the zone (`2026-05-01T09:00:00Z`), or the field gets a `422`. A value that already has a zone keeps it. This covers fields declared as `datetime`, `AwareDatetime`, `PastDatetime` or `FutureDatetime`, also inside lists and nested models, but not inside a union of several types. For a column without a time zone that holds what a clock shows, declare the field as Pydantic's `NaiveDatetime`: it stays as sent. Plain `validate()` leaves every value as it is.

- When the clocks go forward, some times don't exist, and the field is refused. When they go back, a time happens twice, and Karu takes the first one. A form that shows the second one and is saved unchanged therefore moves it to the first.
- A moment that falls outside the years 1 to 9999 in UTC is refused too.
- The `messages()` keys are `timezone_aware`, `skipped_time` and `datetime_out_of_range`.

To fill the input again, write the stored moment as the input wants it, in `APP_TIMEZONE` and to the minute. A template has the `datetime_local` filter, which leaves old input as it is: `value="{{ old('starts_at', booking.starts_at)|datetime_local }}"`. For a React page, pass `karu.dates.to_datetime_local(booking.starts_at)` as the prop. Name the zone beside the input; see [localization](localization.md#react). To read such a value yourself, `karu.dates.from_wall_time(value)` gives a naive `datetime` the app's zone, and raises a `ValueError` for a time that the clocks skip.

`request.validate()` on a `POST`, `PUT`, `PATCH` or `DELETE` refuses a body that is neither JSON nor a form with a `415`, and broken JSON with a `400`. When the query of a `GET` fails and there is no page to go back to (an address that was typed or linked to), the answer is a `422` page instead of a redirect.

**Column limits.** Validation knows the types of your model, not those of your table. Give a field the limits of its column, such as `Field(max_length=255)` for `string()`, `Field(ge=-(2**31), le=2**31 - 1)` for `integer()` and `Field(ge=-(2**63), le=2**63 - 1)` for `big_integer()`. A foreign key's `ge=1` alone leaves the top open, so give it an `le` too. Without them the database refuses a longer text or a larger number when it is saved, which is a `500`. SQLite refuses only numbers of more than 64 bits.

**NUL characters.** `validate()` and `request.validate()` refuse input that has a text with a NUL character (`\u0000`), which PostgreSQL can't store. That is a `422` that names the field, with the `messages()` key `nul_character`. A value that you read without a model, such as with `request.input()`, isn't checked: PostgreSQL refuses it when it is saved, which is a `400` without the field's name.

### Writing rules

A rule is either an object with `check(value, ctx)` (the `Rule` protocol) or a plain callable; sync or `async`. Plain callables may take `(value)` or `(value, ctx)` — the arity is chosen from the signature (a `TypeError` raised *inside* your rule is never retried or masked). Return `None` / `True` for success, or `False`, an error string, or a list of strings for failure:

```python
async def not_booked(value: Any, ctx: ValidationContext) -> str | None:
    slot = ctx.parsed(value)  # typed per the model (datetime here), raw value if unparsable
    if await ctx.db.table("appointments").where("starts_at", slot).exists():
        return "That slot is taken."
    return None


await request.validate(
    CreateBooking, field("starts_at", Custom(not_booked)), field("notes", MaxLen(500))
)
```

`ValidationContext` carries `request`, `app`, `db`, `hasher`, `user`, `data` (the submitted mapping, with defaults for omitted fields), `field_path` (the concrete path, e.g. `lines.2.amount`), `field_names` (the same path in the model's own names), `model` (the class being validated), `parsed(value, default=...)`, `final(value)` and `other(path)` (another field's submitted and final values).

> **Rules see raw values.** `value` and `ctx.data` are the *submitted* values (form strings, JSON numbers as `float`), not Phase-1 parsed ones — use `ctx.parsed(value)` to get the declared type (`int`, `Decimal`, nested models, ...). `ctx.final(value)` returns what the handler will receive, after the model's own validators too. `Exists` / `Unique` compare that value, so `"156"` from a form is bound as `156` (Postgres rejects `bigint = varchar`), and an email that the model lowercases is looked up in lowercase. On a wildcard path they check all items with one or two queries per 500 distinct values.

**Cross-field / model-level errors.** Errors raised in a Pydantic `@model_validator` have no field location and are reported under `__root__` (which also skips every Phase 2 rule). To attach one to a field, raise `FieldError`:

```python
@model_validator(mode="after")
def _balanced(self) -> Entry:
    if sum(ln.debit for ln in self.lines) != sum(ln.credit for ln in self.lines):
        raise FieldError("lines", "Entry is unbalanced.")  # -> errors["lines"]
    return self
```

Inside a nested model the field is prefixed with that model's location (`items.1.end`).

### Precognition

Mark a route `.precognitive()` and add `HandlePrecognition()` to validate a form while the user fills it in. When validation passes, the handler stops there and the client gets a `204`. This holds for `request.validate()`, `validate_request()` and plain `validate()`. If the handler validates twice, pass `final=False` to every call but the last, or the later ones never run. The later fields are checked once the earlier call passes:

```python
filters = await request.validate_query(Filters, final=False)
data = await request.validate(CreateBooking)
```

A `validate()` call inside a rule or `authorize()` never ends the request. In middleware, or anywhere else outside the handler, pass `precognitive=False` to plain `validate()` to get the same.

### File uploads

Declare multipart file fields with `UploadedFile` (no `arbitrary_types_allowed` config needed) and validate size / real content type with `FileRule` or `ImageRule`:

```python
from karu.validation import FileRule, ImageRule, UploadedFile, field


class AssignmentForm(BaseModel):
    title: str
    attachment: UploadedFile
    cover: UploadedFile | None = None


data = await request.validate(
    AssignmentForm,
    field(
        "attachment",
        FileRule(
            max_bytes=10_000_000, mimes=("application/pdf", "text/csv"), extensions=("pdf", "csv")
        ),
    ),
    field("cover", ImageRule(max_bytes=2_000_000)),
)
contents = await data.attachment.read()
```

A file input that the user left empty counts as missing: a required field fails, and an optional one with a default (`= None`) keeps it. `request.file()` returns `None` for it, while `request.files()` still lists it, so repeated rows keep their positions.

Form and query keys with brackets give lists and objects, as Inertia's client and HTML forms send them:

| Keys | What the model gets |
| --- | --- |
| `tags=a&tags=b`, `tags[]=a&tags[]=b`, `tags[0]=a&tags[1]=b` | `tags: ["a", "b"]` |
| `user[name]=Ann` | `user: {"name": "Ann"}` |
| `items[0][name]=a&items[1][name]=b` | `items: [{"name": "a"}, {"name": "b"}]` |

Numbers make a list only when they run from 0 without a gap; otherwise they are the keys of a `dict`. Errors and `Precognition-Validate-Only` use dotted paths, such as `items.0.name`. `request.file("avatar")` and `request.files("attachments")` also find `avatar[0]`, `attachments[]` and `attachments[0]`. `request.form()` and `request.query_params` keep the keys as sent. A row with named fields, such as `items[0][file]`, keeps its place when its file input is left empty and rows follow it; such a row at the end is dropped. In a flat list (`files[0]`, `files[1]`), empty inputs are left out.

Inertia numbers arrays in forms, but not in the query of a `GET` visit. To send a list of objects there, pass `queryStringArrayFormat: "indices"` to the visit.

A request is refused with a `400` when its keys contradict each other (`user` and `user[name]`), give a list of objects without numbers (`items[][name]`), nest more than `Limits(max_depth=10)` levels, or when a query string or form has more than `Limits(max_fields=1000)` keys with brackets.

`FileRule(max_bytes=, mimes=, extensions=, message=)` checks the size (the message writes a round limit such as `8_000_000` as `8 MB`, and `2 * 1024 * 1024` as `2 MB`), the MIME type detected by `sniff_mime()` from the file's **bytes** (never the client's `Content-Type` or the filename alone), and, optionally, the filename extension. `sniff_mime` recognises:

| Kind | MIME types |
| --- | --- |
| Images | `image/png`, `image/jpeg`, `image/gif`, `image/webp`, `image/avif`, `image/heic`, `image/heif`, `image/svg+xml` |
| Markup | `text/html`, `application/xml` |
| Documents | `application/pdf`, `application/zip`, docx/xlsx/pptx (`application/vnd.openxmlformats-officedocument.*`), OpenDocument (`application/vnd.oasis.opendocument.*`), `application/gzip` |
| Audio / video | `video/mp4`, `video/quicktime`, `video/webm`, `video/x-matroska`, `video/x-msvideo`, `audio/mpeg`, `audio/mp4`, `audio/wav`, `audio/ogg`, `audio/flac` |
| Text (only when a `text/*` type is allowed) | `text/plain` (UTF-8, no NUL bytes), refined by extension to `text/csv`, `text/tab-separated-values`, `text/markdown`, `text/html`, `image/svg+xml`, `application/xml`, `text/javascript` |

`mimes=` uses exact MIME matching: allowing `"text/plain"` accepts plain text only, not `.csv`/`.md`/`.html`/`.svg`/`.js` or HTML/SVG/XML payloads disguised with a `.txt` extension. List every text type you want to allow (e.g. `mimes=("text/plain", "text/csv")`). Other formats are rejected when `mimes=` is set — validate them with `extensions=` only, or a `Custom` rule.

### Encrypted values (`karu.crypt.Encrypted[T]`)

`Encrypted[T]` works directly inside Pydantic `BaseModel` schemas (without `arbitrary_types_allowed=True`) as well as ORM columns (`orm.EncryptedText(Encrypted)`):

```python
from pydantic import MISSING, BaseModel
from karu.crypt import Encrypted


class UpdateIntegration(BaseModel):
    api_key: Encrypted[str] | MISSING = MISSING


# Read the inner plaintext via .value (unlike SecretStr.get_secret_value())
if form.api_key is not MISSING:
    raw_key = form.api_key.value
```

- **Access:** Read the unwrapped value with `.value` (distinct from `SecretStr.get_secret_value()`). `repr()` and `str()` always redact it to `"**********"`.
- **Partial updates:** Combine with `pydantic.MISSING` (`Encrypted[str] | MISSING = MISSING`) so omitted `PATCH` fields stay untouched.
- **Fail-closed JSON & OpenAPI:** Serializing an `Encrypted[T]` to JSON fails closed instead of leaking plaintext (`PydanticSerializationError` from `model_dump(mode="json")` / `model_dump_json()`, `TypeError` from Karu's JSON encoder), and JSON Schema / OpenAPI emits `"format": "password"` and `"writeOnly": true`.

## Sessions & CSRF (`karu.session`)

Exports:

- Middleware: `EncryptCookies`, `StartSession`, `ValidateCSRFToken`.
- Session API: `Session`, `current_session`, `SESSION_SCOPE_KEY`, `generate_session_id`, `is_valid_session_id`.
- Stores: `SessionStore`, `CookieSessionStore`, `DatabaseSessionStore`, `FileSessionStore`, `MemorySessionStore`, `RedisSessionStore` (also in `karu.redis`).
- Schema & errors: `create_sessions_table`, `CSRFTokenMismatchError`, `SessionTooLargeError`, `MAX_COOKIE_HEADER_BYTES`.

`stacks.web` starts empty — explicitly register `EncryptCookies()`, `StartSession()`, and `ValidateCSRFToken()` on `stacks.web` inside `Options(middleware=...)`. When `store=None` (the default), `StartSession()` lazily resolves the store from `SESSION_DRIVER` (`cookie`, `database`, `memory`, `file`, or `redis`), or you can pass an explicit store / `options.session_store`. Set `SESSION_SECURE_COOKIE` in `.env` (default `true`; `false` for local HTTP); other cookie and store attributes (`cookie`, `lifetime`, `http_only`, `same_site`, `domain`, `path`, `prefix`, `files_path`) live on `SessionConfig` in code via `Options.configure`.

**Logging out while another request runs.** A request that loaded a session can only update it: if a logout destroyed it meanwhile, the slower request stores nothing and sends no session cookie. Custom stores implement this through `SessionStore.write(session_id, data, lifetime, *, existing=False, user_id=None, ip_address=None, user_agent=None) -> bool`: with `existing=True` it must not create the session, and returns `False` when it is gone. Check a store with `karu.testing.contracts.contract_session_store(store)`. Every server-side store also has `await store.invalidate_user_sessions(user_id) -> int`, which ends the stored sessions of one account. To block an account, also cancel its remember cookies with `await users.update_remember_token(user, None)`, and refuse blocked users in a middleware.

**Limits of the `cookie` driver.** The whole session lives in the browser, so the server can't take back a copy of the cookie: after a logout, a copied cookie works until it expires or the password changes. A slow request can also put the old cookie back after a logout. Use `database`, `redis` or `file` when a logout must be final. A session that doesn't fit into the cookie because of the flashed form input is saved without that input, so the validation errors still show.

`session.regenerate()` and `session.invalidate()` also replace the CSRF token. `SessionGuard` calls them for you at login and logout.

`request.session` works like a `dict`: `session["cart"] = [7]`, `session["cart"]`, `"cart" in session` and `del session["cart"]`. It is `None` on routes without `StartSession()`. `put()`, `forget()` and `pull()` do the same as methods.

On a `Session` instance, read data/flash keys with `session.get(key)` and the CSRF token with `session.token()` (there are no `get_flash()` or `csrf_token()` methods). `StartSession` issues the readable `XSRF-TOKEN` cookie on responses (not `ValidateCSRFToken`). On missing or invalid CSRF tokens, `ValidateCSRFToken` raises `CSRFTokenMismatchError`, which returns HTTP `419` ("Page Expired") with header `X-CSRF-Error: token-mismatch`. When the request carried no session cookie at all, `X-Karu-Reason` is `csrf-session-missing` (instead of `csrf-token-mismatch`) and the message names the cookie and points at `SESSION_SECURE_COOKIE` (a `Secure` cookie is never sent back over plain `http`). For stateless routes without `StartSession()`, pass `ValidateCSRFToken(origin_only=True)` (optionally with `allow_same_site=True`) to validate `Sec-Fetch-Site` or a single matching `Origin` header without creating a session or setting cookies.

## Cache (`karu.cache`) & Redis (`karu.redis`)

Access the per-app `CacheManager` via `app.cache`:

```python
# Cache for 5 minutes (falls back to computing on a miss)
stats = await app.cache.remember("dashboard:stats", 300, lambda: compute_stats())

# Stale-while-revalidate: fresh for 60s, serve stale while refreshing up to 300s
rates = await app.cache.flexible("fx:rates", fresh_ttl=60, stale_ttl=300, factory=fetch_rates)
```

Repositories support:

- Basic ops: `get`, `many`, `pull`, `has`, `put`, `put_many`, `add`, `compare_and_swap`, `touch`, `increment`, `decrement`, `forget`, `flush`, `prune`.
- Compute helpers: `remember(key, ttl, factory)`, `remember_forever(key, factory)`, and stale-while-revalidate `flexible(key, fresh_ttl, stale_ttl, factory)`.
- Locks: `lock(name, seconds=10.0, owner=None)`, `restore_lock(name, owner, seconds=10.0)`, `force_release_lock(name)` (`AtomicLock`, `LockTimeoutError`). A lock always expires, so `seconds` must be positive and finite.

Values are stored as JSON. `remember()` and `flexible()` return the JSON form from the first call on, so a tuple comes back as a list and a `datetime` as a string even when the factory has just run. `ttl=None` means the store's `default_ttl`, if it was registered with one; `remember_forever()` never expires. `pull()` gives a value to one caller only. A `flexible()` factory that asks for its own key raises `RuntimeError`.

`app.cache.memo()` keeps what it reads until the unit of work ends. A write through it goes to the store and the next read comes from there.

With `CACHE_DRIVER=database` the cache uses the app's own connection. Inside `db.transaction()`, cache writes, locks and rate limit hits belong to that transaction: other connections see them on commit and a rollback undoes them. Take locks and count attempts outside the transaction.

Stores exported by `karu.cache`: `MemoryStore`, `FileStore`, `DatabaseStore`, `DiscardStore`, `FailoverStore`, `ManyStore`, `EnvelopeStore`, `MemoRepository`, `LockStore`, `PruningStore`, `Store`, `Envelope`, `create_cache_tables`.

Select the default store via `CACHE_DRIVER`: `memory` (default), `database`, `file` (directory configured by `CacheConfig.path`, defaulting to `<env.root>/storage/cache`), `failover` (uses `RedisCacheStore` primary when `CACHE_URL`, `REDIS_URL`, or `"cache"`/`"default"` in `options.redis_urls` is configured, falling back to `FileStore` or `MemoryStore` for cache reads/writes while keeping distributed locks fail-closed on Redis; otherwise `FileStore` primary falling back to `MemoryStore`, or `MemoryStore` if the file store cannot initialize), `discard`, or `redis` (`CACHE_URL` / `REDIS_URL` / `options.redis_urls`). For custom failover pairs, pass `Options(cache_stores={"default": FailoverStore(primary, fallback)})`. `cache_stores` must include a `"default"` store.

A `FailoverStore` copies nothing between its two stores: a key changed or forgotten during an outage has its old value again when the primary comes back, until that value expires. Use short TTLs for anything that must not be stale. Locks stay on the primary and raise while it is down; `failover_locks=True` moves them to the fallback, where two owners can hold the same lock.

Console commands (always registered on `default_commands()`; database-backed stores require `karu[sqlite]`/`karu[postgres]`): `cache:clear [store]` and `cache:prune [store]`. For `cache_migration()`, `create_cache_tables()`, and distributed lock examples, see [Cache](async-and-operations.md#cache-karucache).

`karu.redis` (requires `karu[redis]`) exports `Connections`, `RedisCacheStore`, and `RedisSessionStore`.

## Rate Limiting (`karu.rate`)

Apply fixed-window rate limiting with `Throttle` middleware. It counts by signed-in user, for guests by IP network (`request.ip_network`, with **IPv6 `/64` grouping**), or by a custom `key_fn`. Put it after `Authenticate()`, because a user who isn't signed in yet counts as a guest. Pass `key_fn=lambda request: request.ip_network` to count everyone by network. Routes with the same limit share one count per client, and different limits are counted apart:

```python
from karu.rate import Throttle

r.post("/login", login).middleware(Throttle(max_attempts=5, decay_seconds=60.0))
```

If the cache store fails, as when Redis is down with `CACHE_DRIVER=redis`, throttled routes and logins answer `503` with `Retry-After`: attempts that nobody counts are not let through. Use `CACHE_DRIVER=failover` to go on counting in a local store during an outage, separately on each server.

Other exports: `RateLimiter` (`hit`, `check`, `attempt`, `clear`, `remaining`, `available_in`, `define`/`for_`, `limiter`, `has`, `names`), `RateLimitContentionError`, `Limit` (`per`, `per_second`, `per_minute`, `per_hour`, `per_day`, `none`), `Quota`, `RateLimiterFn`, and `TooManyAttemptsError`. Counting is atomic: every built-in store (memory, file with `flock`, database by locking the row on SQLite/Postgres, Redis via one Lua script) implements `increment_window(key, *, ttl) -> (count, reset_at)` (protocol `karu.cache.store.WindowStore`, also on `Repository`/`CacheManager`), so N concurrent hits count exactly N with no false 429s. Custom stores without it fall back to compare-and-swap with jittered back-off; if contention persists `hit` raises `RateLimitContentionError` and `attempt` fails closed (denies) instead of blind-writing. Verify a custom store with `karu.testing.contracts.contract_atomic_window_counter(store)`.

Named limiters are per-`App`: register them at boot with `r.rate_limiter("api", fn)` on the `Registrar` (duplicate names fail startup) or `app.rate_limiter.define("api", fn)` (alias `for_`), for example `lambda request: Limit.per_minute(60, key=request.ip)`, and resolve them with `Throttle("api")` (or `Throttle.named("api")` / `Throttle(name="api")`; raises `KeyError` if unregistered). `fn` may be async; return `Limit.none()` (or `None`) to bypass throttling, or `max_attempts <= 0` (in either `Throttle(0)` or `Limit.per_*(0)`) to deny all requests with `429`.

## Password Hashing (`karu.hash`)

`Hasher` defaults to Argon2id via `argon2-cffi` on a bounded concurrency pool (`HASH_DRIVER` accepting `"argon2"`, `"argon2id"`, or `"bcrypt"`; `HASH_BCRYPT_ROUNDS` defaulting to `12`; plus `HASH_MAX_CONCURRENCY`, `HASH_TIME_COST`, `HASH_MEMORY_COST`, `HASH_PARALLELISM`). Install `karu[bcrypt]` for bcrypt support. Instantiate `Hasher()` directly or use `app.hasher` (there are no module-level `make()`/`check()` functions in `karu.hash`).

- Methods: `await make(password)`, `await check(password, hashed)`, `needs_rehash(hashed)`, `await dummy_check()`, `close()`.
- `check()` returns `False` for a password that is too long and for a damaged hash, and takes as long as for a wrong password.
- Policy & constants: `PasswordRule`, `MAX_PASSWORD_BYTES`, `MAX_BCRYPT_BYTES`.

## Authentication & Authorization (`karu.auth`)

`karu new --auth` makes an app with sign-up, login, email verification and password reset. [Build Login](authentication.md) explains them, and how to add them to an existing app.

Guards and helpers:

- Guards: `SessionGuard`, `ViaGuard` / `via(...)` (`via(api_token)` for [API tokens](#api-tokens), or your own resolver), `Users`, `ModelUsers`, `EmailVerifier`, `Authenticatable`. In your own `Users` provider, `update_password(user, hash, verified=old_hash)` must compare and write in one statement and return `False` if another hash is stored. Test it with `contract_users_provider`. An `EmailVerifier` likewise returns `False` from `mark_email_as_verified(user)`, and stores nothing, if `user`'s address is no longer the stored one; pass `change_email=` to the contract to test that.
- Middleware: `Authenticate`, `RedirectIfAuthenticated`, `RequireVerifiedEmail`. Their `redirect_to` is an address, or a function that returns one for each request, such as `lambda: route_path("billing.login")` in a package. `Authenticate` remembers the page, for `redirect_intended()`. When a guest sent a form, for example because the login ended meanwhile, that is the page with the form, and the flashed `error` says "Please log in to continue.": `flash.error` in React, `flash("error")` in templates. A template form whose whole session is gone gets the `419` page first, without that message; its "Try again" link leads through the login back to the form.
- **One user provider.** Declare it once, `Options(users=ModelUsers(User, remember_token_col="remember_token_hash"))` (add `# noqa: S106` when Ruff's `"S"` rules are enabled, or map `mapped_column("remember_token", ...)` on the model so the default `"remember_token"` applies without passing `remember_token_col`): WebSocket auth uses it, and `Authenticate()` / `RedirectIfAuthenticated()` with no argument derive their `SessionGuard` from it (`app.session_guard`, also what handlers should use for `await request.app.session_guard.attempt_throttled(request, email, password)`, `.login(request, user)`, `.logout(request)`). Pass an explicit guard (`Authenticate(SessionGuard(users, ...))`) only to customize it. `ModelUsers` with no `db=` uses the request's scope database, and `StartSession()` with no store resolves one from `SESSION_DRIVER`, so no lazy wrappers are needed.
- **`ModelUsers` columns.** `email_col`, `password_col` and `remember_token_col` take the name of a database column or of the model's field. With a SQLAlchemy model, a provider also loads the class's subclasses, unless they have separate tables without a parent row. Code that works with any app's users, such as a package's command, reads the class and its fields from the provider's `model`, `email_field`, `password_field` and `remember_token_field` (`None` if the model has no such column), and saves a new user with `await users.create(**fields)`, where the password is already hashed.
- **Several kinds of users.** A login belongs to the class of the user that logged in. With `customers` and `admins` tables, give each its own `SessionGuard(ModelUsers(...))`: customer 1 is never accepted where `Authenticate(admin_guard)` asks for an admin. `login()` and `update_password()` raise `TypeError` for a user of another class than the guard's provider loads. `login()` keeps the other data in the session, also when someone else was logged in. Call `logout()` first if it should not reach the new user. A session holds one login at a time, and renaming or moving the user class logs its users out.
- **Setting `session.user_id` logs nobody in.** Use `guard.login(request, user)` or `attempt_throttled()`. Your own session keys, such as `user_id` while waiting for a second factor, have no meaning for the guard.
- **The signed-in user in a handler.** `auth.require_user(User)` returns the `User`, or answers `401` when nobody is signed in, so the type checker knows it isn't `None`. `auth.user(User)` returns `None` for a guest. Both raise `TypeError` when the user is of another class.
- Current actor: `require_user()`, `user()`, `id()`, `check()`, `via_remember()`, `set_current_user()`, `with_user()`, `redirect_intended()`, `queue_auth_cookie()`, `apply_pending_auth_cookies()`.
- Events: `Attempting`, `LoggedIn`, `LoggedOut`, `LoginFailed`, `LoginThrottled`, `PasswordReset`, `Verified`. A `LoggedIn` listener that raises refuses the login, unless it is queued or runs after commit. It doesn't run when a remember cookie starts a new session, so check things that can change later, such as a suspended account, in middleware.
- Policies (fail-closed): `Ability[U]`, `GuestAbility[U]`, `Decision`, `allow()`, `deny()`, `deny_with_status()`, `deny_as_not_found()`, `await check_ability()`, `await authorize()`, `await allows()`, `await denies()`.
- Password reset: `PasswordBroker`, `create_password_reset_tokens_table`, `hash_reset_token`.

**Policies.** `Ability(fn, *, user_type=None, allow_guest=False, name=None)` wraps `fn(user, *args)` (sync or async) returning `Decision | bool` (anything else is a `TypeError`); `*args` are the extra arguments given to `authorize()`. Guests (`user()` is `None`) are denied before `fn` runs unless the ability is a `GuestAbility` (then `fn` gets `None`); a `user_type` mismatch is denied too. Pass `user=` to check someone other than the current user. Every check is async, so **always `await` it**:

```python
from karu import db
from karu.auth import Ability, Decision, authorize, deny_as_not_found


def _update_post(user: User, post: Post) -> Decision | bool:
    return post.author_id == user.id or deny_as_not_found()


update_post = Ability(_update_post, user_type=User)


async def update(request: Request) -> Response:
    async with db.session() as session:
        post = await session.get_one(Post, request.path_int("id"))
    await authorize(update_post, post)  # 403 / 404 per the Decision
    if await allows(update_post, post):  # bool checks: await allows()/denies()
        ...
```

A missing `await` fails closed: `authorize(...)` returns an awaitable that registers itself on the request, and if the handler (or route middleware) returns without awaiting it the request becomes a `500` in every environment (`X-Karu-Reason: authorization-not-awaited`; the error is reported, and the exception rolls back a surrounding transaction). Using an un-awaited `allows()` / `denies()` as a bool raises `TypeError`, and outside a request an un-awaited check emits a `RuntimeWarning` when collected. A handler that *returns* an un-awaited coroutine (`return disk_download(...)`) gets a `500` naming the missing `await`.

**What ends a login.** Sessions and remember cookies are signed together with the user's current password hash, so this works with every session driver:

| Call | Effect |
| --- | --- |
| `await guard.logout(request)` | Logs out here and cancels the user's remember cookies on every device |
| `await guard.logout_current_device(request)` | Logs out here only |
| `await guard.logout_other_devices(request, current_password)` | Logs out everywhere but here; `UnauthorizedError` if the password is wrong |
| `await guard.update_password(user, new_password)` | Stores the password and logs out everywhere but in the current request |
| `await guard.change_password(user, current_password, new_password)` | The same for a form that asks for the old password: a wrong one raises `UnauthorizedError`, and a password reset at the same moment isn't undone |
| `await broker.reset(email, token, new_password)` | Stores the password and logs out everywhere |

Changing `auth_password()` in any other way, such as by saving a new hash on the model, also ends all logins of that user. A user without a password, whose `auth_password()` is `""` as with social login, is told apart from a later one with the same id by the model's `created_at` (`orm.Timestamps` adds it), so keep that column: in tables made before Karu 0.0.8, SQLite gives the id of a deleted user to the next one. Call `karu.broadcast.disconnect_user(user)` after it, to close their open WebSockets too. A `LoggedOut` listener that raises is reported and doesn't stop the logout. Remember cookies expire on the server after `SessionGuard(remember_for=...)` seconds, 30 days by default.

**Pages of signed-in users stay out of the browser's cache.** An HTML response made while `auth.user()` is set gets `Cache-Control: no-store`, so that the Back button doesn't show it after a logout. A `Cache-Control` header that you set yourself is kept, unless it only says `private`.

**Store email addresses in lower case.** `ModelUsers.find_by_email()` looks for the address as typed and in lower case. An address saved as `Ada@Example.com` is only found when it is typed exactly like that. The `User` model of a new app changes `email` to lower case whenever it is set. Do the same in the form, so that `Unique` compares what will be stored:

```python
from typing import Annotated

from pydantic import BaseModel, StringConstraints
from karu.validation import Unique, field

type EmailAddress = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, to_lower=True, max_length=255, pattern=r"^[^@\s]+@[^@\s]+$"
    ),
]


class RegisterForm(BaseModel):
    email: EmailAddress


form = await request.validate(RegisterForm, field("email", Unique("users", "email")))
```

**Password resets.** `PasswordBroker(db, users, hasher, *, table="password_reset_tokens", expires_seconds=3600, resend_seconds=60, on_send_reset=None, clock=None, events=None)`. `await broker.send_reset_link(email, url_builder=None) -> bool` stores a SHA-256 hashed single-use token (returns `False` when it sent nothing; answer the same either way) and calls `on_send_reset(user, raw_token, reset_url)` (sync or async; `reset_url` is `url_builder(raw_token)` or `""`), which is where you send the mail. Queue it (`make_password_reset_sender(app.mail, queue=True)` from `karu.mail`) instead of sending it there, with a queue driver other than `sync`: otherwise the response takes longer for addresses that have an account. An address gets at most one link per `resend_seconds`, counted in the database for all servers. A request that comes sooner returns `False`, as for an unknown email, and the link that was sent stays valid. Tell everyone to wait before they ask again. A link that was used, or whose mail raised in `on_send_reset`, doesn't count, and `resend_seconds=0` turns the wait off. `await broker.reset(email, raw_token, new_password) -> bool` checks expiry and the digest, hashes the new password, consumes the token and dispatches `PasswordReset` when `events=` is set. Build the broker per request (`PasswordBroker(request.app.db, app_users, request.app.hasher, on_send_reset=...)`).

**Token / header auth with `via()`.** `via(resolver)` builds `ViaGuard` middleware from `resolver(request) -> user | None` (sync or async). A non-`None` result is bound as the current user (`auth.user()` / `auth.id()` / `auth.check()`); `None` means `401` (`unauthenticated`) with `WWW-Authenticate: Bearer` when no token was sent, or RFC 6750 `WWW-Authenticate: Bearer error="invalid_token"` when a Bearer token was presented and rejected. `.optional()` lets guests through, `.or_session(guard)` falls back to a `SessionGuard`, and `ViaGuard((r1, r2))` tries several resolvers. For bearer tokens, use [API tokens](#api-tokens). Your own resolver is for other schemes, such as a key in another header.

`auth.id()` returns the principal's `auth_id()`, else its `int`/`str` `id` attribute, so token principals and `set_current_user()` guests need not implement the whole `Authenticatable` protocol; a bound principal with neither raises `TypeError` instead of returning `None` (so per-user rate-limit or cache keys never collapse into one shared bucket).
- **Sending the verification mail.** Queue it, or a mail server that is down fails the registration after the user was saved: `await send_verification_email(request.app, user, "verification.verify", make_verification_sender(request.app.mail, queue=True))`, with the name of your route that calls `verify_email_request`. With `QUEUE_DRIVER=sync`, the default, the mail is still sent during the request; choose another driver and run `queue:work` in production.
- Email verification: `MustVerifyEmail`, `signed_verification_url`, `send_verification_email`, `await verify_email_request(request, user, *, users=None, events=None) -> bool`. It checks the link, calls `user.mark_email_as_verified()` and stores the fields that this changed through `users` (by default `Options.users`). If the address was changed since `user` was loaded, the link is refused with a `403`. For users from another provider, pass that one as `users=`. With a user provider that has no `mark_email_as_verified(user)`, save the user yourself.
- Hashing helpers: `hash_email`, `hash_remember_token`, `hash_throttle_key`.

> **The column behind `remember_token()`:** In a SQLAlchemy model, write `remember_token_hash: Mapped[str | None] = mapped_column("remember_token", info=orm.HIDDEN, default=None)`. The field can't be called `remember_token`, because `Authenticatable` has a method of that name. Pass `remember_token_col="remember_token_hash"` (with `# noqa: S106` when Ruff's `"S"` rules are enabled, matching `make:model User`, or omit it when the column is mapped as `mapped_column("remember_token", ...)` so the default `"remember_token"` applies) to `ModelUsers`, and implement `def remember_token(self) -> str | None: return self.remember_token_hash` and `def set_remember_token(self, token: str | None) -> None: self.remember_token_hash = token`.
>
> **HTML redirects vs JSON `401` on `Authenticate`:** `Authenticate` returns `401` JSON when `request.expects_json()` is true (including requests with `Accept: */*`, the `httpx2` / `TestClient` default) and redirects to `redirect_to` when `Accept: text/html` is sent.

### API tokens

Karu keeps API tokens in a table: a hash of the secret, a name, scopes, an optional expiry, the last use, and optionally the user they act for. Add the table with a migration:

```python
from karu.auth import create_api_tokens_table
from karu.migrate import Migration
from karu.schema import Schema


async def up(schema: Schema) -> None:
    await create_api_tokens_table(schema, users_table="users")


MIGRATION = Migration(name="m<time>_create_api_tokens", up=up)
```

With `users_table`, a token can belong to a user, and deleting the user deletes their tokens. Pass `user_key="uuid"` or `"ulid"` if that is what the table's `id` is. Leave `users_table` out in an app without users.

An app made with `karu new --api` has this table already, without users, and routes that need a token. When you add a `users` table later, let tokens belong to users with another migration (`t.uuid("user_id")` or `t.ulid("user_id")` if that is what the `id` of your users is):

```python
def _owner(t: Blueprint) -> None:
    t.foreign_id("user_id").nullable().index().constrained("users", on_delete="cascade")


async def up(schema: Schema) -> None:
    await schema.alter("api_tokens", _owner)
```

Sign requests in with `via(api_token)`, and name what a route needs with `RequireTokenScopes`:

```python
from karu.auth import RequireTokenScopes, api_token, via
from karu.rate import Throttle


def register(router: Router, cfg: Config) -> None:
    router.middleware(Throttle(300, 60), via(api_token), Throttle(60, 60)).group(_with_token)


def _with_token(router: Router) -> None:
    router.get("/orders", orders.index).middleware(RequireTokenScopes("orders:read"))
    router.post("/orders", orders.store).middleware(RequireTokenScopes("orders:write"))
```

- **Two throttles.** Requests that the guard refuses never reach the second `Throttle`, which counts each user or token. The first one counts them by network. Give it a higher limit, because one network can have many clients.
- **Who is signed in.** `auth.user()` is the token's user, so policies work as they do with a session. A token without a user, for a program rather than a person, is itself the user: an `ApiToken`. Its `auth.id()` is `token:` and the id of the token, which no user has and no later token gets. Check the type in policies that serve both, as `Ability(..., user_type=User)` does. `auth.current_token()` returns the token in both cases, and `None` when the request came without one.
- **Scopes** are names of your choice, in ASCII without spaces, quotes and backslashes, and `"*"` stands for all of them. `RequireTokenScopes` answers `403` unless the token has every scope it names. `auth.token_allows("orders:write")` asks the same in a handler or policy. Scopes limit tokens, not people: with `via(api_token).or_session(guard)`, a user who signed in with a session has every scope. They don't replace policies: a scope says what the token may do, and a policy says to which rows.
- The OpenAPI document lists the scopes of each route.

`app.api_tokens` manages the tokens:

```python
created = await request.app.api_tokens.create(
    "Laptop", user=user, scopes=["orders:read"], expires_in=timedelta(days=90)
)
created.plain_text  # show it now: only its hash is stored
```

| Method | Does |
| --- | --- |
| `await create(name, scopes=[...], user=user, expires_in=...)` | Stores a token and returns a `NewApiToken` with `token` and `plain_text`. Leave `user` out for a program; `None` is refused, so that a guest never makes one by accident. Without `expires_in` it works until it is revoked |
| `await all(owner=user)` | The user's tokens, the newest first. Without `owner`, everyone's |
| `await revoke(token_id, owner=user)` | Deletes a token and returns whether there was one. Always pass `owner` when the id comes from a user, so that they can't revoke someone else's |
| `await revoke_all(owner=user)` | Deletes all the user's tokens |
| `await prune(older_than=timedelta(days=30))` | Deletes tokens that expired that long ago |
| `await find(plain_text)` | The `ApiToken` with this secret, or `None`. To sign requests in, use `authenticate(request)`, which also applies the scopes |

From the command line: `token:create <name> --scope=<scope> [--user=<id>] [--days=<n>]`, `token:list`, `token:revoke <id>` and `token:prune --days=<n>`, which you can put on the schedule.

Tokens keep working when the user changes their password. Call `revoke_all(owner=user)` where that should end them. A revoked token is refused from the next request on, but a WebSocket that is already open stays open: `broadcast.disconnect_user(user)` closes it.

For a second class of users, give them a table and a store of their own: `create_api_tokens_table(schema, users_table="admins", table="admin_tokens")` and `via(lambda request: ApiTokens(request.app.db, admins, table="admin_tokens").authenticate(request))`. Pass the user as `owner=` there, not a token of the other store.

### Teams (`karu-contrib[teams]`)

`karu new --auth --teams` makes an app in which signed-in users make teams and invite each other. The roles of such an app are in `app/roles.py`. To add the module (`karu-contrib[teams]`) to an existing app, see [the teams guide](https://github.com/antosubash/karu-contrib/blob/main/docs/teams.md), which also has the pages, the functions and the rules for invitations.

It has two kinds of roles, which never mix. `can("app:operate")` asks for a role in the whole app, and `team_can("projects:edit")` for a role in the current team. Both are an `Ability`, so `authorize()` and `allows()` take them.

A model with the mixin `TeamOwned` is limited to the current team by every `db.session()`, as [rows of separate tenants](models-and-factories.md#rows-of-separate-tenants). Put `InTeam()` after `Authenticate()` on routes below `/teams/{team}` (for non-members, `InTeam()` returns `404 Not Found` rather than `403` to prevent team enumeration), and use `async with as_team(team_id):` in a job or command. `contract_team_models(Base)` from `karu_contrib.teams.testing` fails for a model that looks like a team's but lacks the mixin.

**The row filter covers nothing else.** Name the team yourself in each of these:

| What | How to include the team |
| --- | --- |
| Raw SQL | `await db.select("SELECT name FROM projects WHERE team_id = :team", {"team": current_team().id})` |
| `db.table()` | `db.table("projects").where("team_id", current_team().id)`, and set `team_id` in each row that you insert |
| Search | One index holds the records of all teams. Return `team_id` from `to_searchable_array()`, and add `.where("team_id", current_team().id)` to every query |
| Files | A folder for each team: `f"teams/{current_team().id}/logo.png"`. Check the team again before you serve a file or sign its URL |
| Cache keys | `f"teams:{current_team().id}:stats"` |
| Live channels | Put the id in the name, and let only members join, as below |

```python
from karu import Registrar, auth
from karu_contrib.teams import teams_of


async def _in_team(requester: object, team: str) -> bool:
    del requester
    user = auth.user()
    return user is not None and any(one.team.id == team for one in await teams_of(user))


def register(r: Registrar) -> None:
    r.channel("private-teams.{team}", _in_team)
```

## Social OAuth2 (`karu.auth.social`)

Install `karu[social]` (Authlib). Register providers on `Options(social_providers={...})` (accepts a mapping, `Callable[[Config], Mapping]`, or `Callable[[Config, Env], Mapping]`) and access via `app.social.driver("google")` or typed `app.social.driver("oidc", OIDCProvider)`:

- Providers: `GitHubProvider`, `GoogleProvider`, `MicrosoftProvider`, `OIDCProvider`.
- Core types: `SocialManager`, `OAuthConfig`, `OAuthError`, `OAuthProvider`, `OIDCDiscovery`, `SecretStr`, `SocialUser`, `validate_oauth_url`, `PENDING_LOGIN_SESSION_KEY`.
- `OAuthProvider` automatically routes outbound discovery, JWKS, token, and userinfo requests through an active `HttpFake` (`client.fake_http()`) when `transport=None`.
- `OAuthError` uses HTTP `400` by contract (including state/replay/binding mismatches); catch `OAuthError` and re-raise `karu.web.ForbiddenError` if you want `403`.
- Link accounts by provider name and `SocialUser.id`, not by email. If you do match by email, require `email_verified`: it is `True` only when the provider confirmed the address. The account in your app must have a verified address too (`has_verified_email()`), because anyone can sign up with an address that isn't theirs. For an account without one, ask the person to log in with its password first, or to reset it. It is always `False` for Microsoft, where an organization's administrator can enter any address. `SocialUser.claims["tid"]` tells you which organization the person comes from.
- A provider's `id_token` is checked every time: its signature against the provider's published keys, then its issuer, audience, expiry and nonce. `GoogleProvider`, `MicrosoftProvider`, and `OIDCProvider` need no extra setup for this.
- **`OIDCProvider`** connects to any standards-compliant OpenID Connect provider (Keycloak, Auth0, Okta, Authentik, Microsoft Entra single-tenant, self-hosted IdPs) from its HTTPS `issuer` URL:
  - Fetches and caches `{issuer}/.well-known/openid-configuration` (verifying exact `issuer` match per OIDC Discovery 1.0 §4.3) and JWKS per provider instance for `discovery_ttl` seconds (default `3600.0`).
  - `await provider.redirect(request)` and `await provider.user(request)` are async; pass `claim_map=` to remap `id`/`sub`, `email`, `email_verified`, `name`, `avatar`/`picture`, or custom attributes (including nested dot-paths such as `{"roles": "realm_access.roles"}`) into `SocialUser` / `SocialUser.raw`.
  - Set `fetch_userinfo=False` (or omit `userinfo_endpoint` in discovery) to build `SocialUser` from verified ID token claims alone.
  - Call `await provider.logout_url(id_token_hint=..., post_logout_redirect_uri=..., state=...)` for RP-initiated logout when the provider advertises `end_session_endpoint`.
- Your own `OAuthProvider` subclass sets `authorize_url`, `token_url` and `userinfo_url`. If the provider returns an `id_token`, also set `jwks_url` and `issuers`, or the login is refused. `RS256` and `ES256` signatures are accepted.
