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


async def store(r: Request):
    data = await validate_request(
        r,
        CreateUser,
        field("email", Unique("users", "email")),
    )
    ...
```

Key exports in `karu.validation`:

- Core: `validate(cls, data, *inline_rules, bag="default", ...)`, `validate_request(r, cls, *inline_rules, bag="default", query_only=False)`, `ValidationError`, `can_use_raw_json_fast_path`.
- On requests: `await r.validate(cls, *inline_rules, bag="default")` (body) and `await r.validate_query(cls, *inline_rules, bag="default")` (query string) wrap `validate_request`. There are no `validate_into` / `query_into` helpers.
- Rule framework: `Rule`, `FieldRule`, `ValidationContext`, `field`, `Custom`.
- Built-in rules: `Unique`, `Exists`, `Password`, `CurrentPassword`, `Confirmed`, `Contains`, `Distinct`, `In`, `NotIn`, `MinLen`, `MaxLen`, `RequiredIf`, `RequiredWithout`.
- File & image rules: `FileRule`, `ImageRule`, `sniff_mime`.
- Secret scrubbing: `DEFAULT_DONT_FLASH`, `model_dont_flash`, `scrub_old_input`.
- Precognition: `HandlePrecognition`, `PrecognitionShortCircuit`, `is_precognition_request`, `parse_validate_only`, `filter_precognition_errors`, `precognition_success_response`.

> **Omitted vs explicit `null`:** `Sometimes[T]` and `UNSET` are re-exported from `karu.validation` (canonical definition in `karu._internal.json`) so Pydantic models and `db.values()` can distinguish omitted keys from explicit `None`.
>
> **`pydantic.EmailStr`:** Karu installs `pydantic` without the `[email]` extra. Using `EmailStr` requires adding `email-validator` (`uv add email-validator` or `pydantic[email]`), or validating email format with `Custom(...)`.
>
> **`Password` rule usage:** `Password` wraps a `karu.hash.PasswordRule` instance (not `min=` keyword arguments), e.g. `field("password", Password(PasswordRule().min(8)))`.

## Sessions & CSRF (`karu.session`)

Exports:

- Middleware: `EncryptCookies`, `StartSession`, `ValidateCSRFToken`.
- Session API: `Session`, `current_session`, `SESSION_SCOPE_KEY`, `generate_session_id`, `is_valid_session_id`.
- Stores: `SessionStore`, `CookieSessionStore`, `DatabaseSessionStore`, `FileSessionStore`, `MemorySessionStore`, `RedisSessionStore` (also in `karu.redis`).
- Schema & errors: `create_sessions_table`, `CSRFTokenMismatchError`, `SessionTooLargeError`, `MAX_COOKIE_HEADER_BYTES`.

`stacks.web` starts empty — explicitly register `EncryptCookies()`, `StartSession()`, and `ValidateCSRFToken()` on `stacks.web` inside `Options(middleware=...)`. When `store=None` (the default), `StartSession()` lazily resolves the store from `SESSION_DRIVER` (`cookie`, `database`, `memory`, `file`, or `redis`), or you can pass an explicit store / `options.session_store`. Cookie attributes are configured via `SESSION_COOKIE`, `SESSION_LIFETIME`, `SESSION_SECURE_COOKIE`, `SESSION_HTTP_ONLY`, `SESSION_SAME_SITE`, `SESSION_DOMAIN`, `SESSION_PATH` (the HTTP cookie `Path`, default `"/"`), and `SESSION_PREFIX` (Redis key prefix, default `"karu_sess:"`; set per app when apps share a Redis). For `SESSION_DRIVER=file`, override the session directory with `SESSION_FILES_PATH` (defaults to `<env.root>/storage/sessions`; relative paths resolve against `env.root`).

On a `Session` instance, read data/flash keys with `session.get(key)` and the CSRF token with `session.token()` (there are no `get_flash()` or `csrf_token()` methods). `StartSession` issues the readable `XSRF-TOKEN` cookie on responses (not `ValidateCSRFToken`). On missing or invalid CSRF tokens, `ValidateCSRFToken` raises `CSRFTokenMismatchError`, which returns HTTP `419` ("Page Expired", as in Laravel; it was `403` in v0.1.0) with header `X-CSRF-Error: token-mismatch`. When the request carried no session cookie at all, `X-Karu-Reason` is `csrf-session-missing` (instead of `csrf-token-mismatch`) and the message names the cookie and points at `SESSION_SECURE_COOKIE` (a `Secure` cookie is never sent back over plain `http`).

## Cache (`karu.cache`) & Redis (`karu.redis`)

Access the per-app `CacheManager` via `app.cache`. Repositories support:

- Basic ops: `get`, `many`, `pull`, `has`, `put`, `put_many`, `add`, `compare_and_swap`, `touch`, `increment`, `decrement`, `forget`, `flush`, `prune`.
- Compute helpers: `remember(key, ttl, factory)`, `remember_forever(key, factory)`, and stale-while-revalidate `flexible(key, fresh_ttl, stale_ttl, factory)`.
- Locks: `lock(name, seconds=10.0, owner=None)`, `restore_lock(name, owner, seconds=10.0)`, `force_release_lock(name)` (`AtomicLock`, `LockTimeoutError`).

Stores exported by `karu.cache`: `MemoryStore`, `FileStore`, `DatabaseStore`, `DiscardStore`, `FailoverStore`, `ManyStore`, `EnvelopeStore`, `MemoRepository`, `LockStore`, `PruningStore`, `Store`, `Envelope`, `create_cache_tables`.

Select the default store via `CACHE_DRIVER`: `memory` (default), `database`, `file` (directory configured by `CACHE_PATH`, defaulting to `<env.root>/storage/cache`), `failover` (uses `RedisCacheStore` primary when `CACHE_URL`, `REDIS_URL`, or `"cache"`/`"default"` in `options.redis_urls` is configured, falling back to `FileStore` or `MemoryStore` for cache reads/writes while keeping distributed locks fail-closed on Redis; otherwise `FileStore` primary falling back to `MemoryStore`, or `MemoryStore` if the file store cannot initialize), `discard`, or `redis` (`CACHE_URL` / `REDIS_URL` / `options.redis_urls`). For custom failover pairs, pass `Options(cache_stores={"default": FailoverStore(primary, fallback)})`.

Console commands (always registered on `default_commands()`; database-backed stores require `karu[sqlite]`/`karu[postgres]`): `cache:clear [store]` and `cache:prune [store]`.

`karu.redis` (requires `karu[redis]`) exports `Connections`, `RedisCacheStore`, and `RedisSessionStore`.

## Rate Limiting (`karu.rate`)

Apply fixed-window rate limiting with `Throttle` middleware (keyed by client IP network with **IPv6 `/64` grouping** via `r.ip_network`, or a custom `key_fn`):

```python
from karu.rate import Throttle

r.post("/login", login).middleware(Throttle(max_attempts=5, decay_seconds=60.0))
```

Other exports: `RateLimiter` (`hit`, `check`, `attempt`, `clear`, `remaining`, `available_in`, `define`/`for_`, `limiter`, `has`, `names`), `RateLimitContentionError`, `Limit` (`per`, `per_second`, `per_minute`, `per_hour`, `per_day`, `none`), `Quota`, `RateLimiterFn`, and `TooManyAttemptsError`. Counting is atomic: every built-in store (memory, file with `flock`, database via `INSERT .. ON CONFLICT DO UPDATE .. RETURNING` on SQLite/Postgres, Redis via one Lua script) implements `increment_window(key, *, ttl) -> (count, reset_at)` (protocol `karu.cache.store.WindowStore`, also on `Repository`/`CacheManager`), so N concurrent hits count exactly N with no false 429s. Custom stores without it fall back to compare-and-swap with jittered back-off; if contention persists `hit` raises `RateLimitContentionError` and `attempt` fails closed (denies) instead of blind-writing. Verify a custom store with `karu.testing.contracts.contract_atomic_window_counter(store)`.

Named limiters are per-`App`: register them at boot with `r.rate_limiter("api", fn)` on the `Registrar` (duplicate names fail startup) or `app.rate_limiter.define("api", fn)` (alias `for_`), for example `lambda r: Limit.per_minute(60, key=r.ip)`, and resolve them with `Throttle("api")` (or `Throttle.named("api")` / `Throttle(name="api")`; raises `KeyError` if unregistered). `fn` may be async; return `Limit.none()` (or `None`) to bypass throttling, or `max_attempts <= 0` (in either `Throttle(0)` or `Limit.per_*(0)`) to deny all requests with `429`.

## Password Hashing (`karu.hash`)

`Hasher` defaults to Argon2id via `argon2-cffi` on a bounded concurrency pool (`HASH_DRIVER` accepting `"argon2"`, `"argon2id"`, or `"bcrypt"`; `HASH_BCRYPT_ROUNDS` defaulting to `12`; plus `HASH_MAX_CONCURRENCY`, `HASH_TIME_COST`, `HASH_MEMORY_COST`, `HASH_PARALLELISM`). Install `karu[bcrypt]` for bcrypt support. Instantiate `Hasher()` directly or use `app.hasher` (there are no module-level `make()`/`check()` functions in `karu.hash`).

- Methods: `await make(password)`, `await check(password, hashed)`, `needs_rehash(hashed)`, `await dummy_check()`, `close()`.
- Policy & constants: `PasswordRule`, `MAX_PASSWORD_BYTES`, `MAX_BCRYPT_BYTES`.

## Authentication & Authorization (`karu.auth`)

Guards and helpers:

- Guards: `SessionGuard`, `ViaGuard` / `via(...)` (API token and custom header/request guard pattern), `Users`, `ModelUsers`, `Authenticatable`.
- Middleware: `Authenticate`, `RedirectIfAuthenticated`, `RequireVerifiedEmail`.
- **One user provider.** Declare it once, `Options(users=ModelUsers(User, remember_token_col="remember_token_hash"))`: WebSocket auth uses it, and `Authenticate()` / `RedirectIfAuthenticated()` with no argument derive their `SessionGuard` from it (`app.session_guard`, also what handlers should use for `await r.app.session_guard.attempt_throttled(r, email, password)`, `.login(r, user)`, `.logout(r)`). Pass an explicit guard (`Authenticate(SessionGuard(users, ...))`) only to customize it. `ModelUsers` with no `db=` uses the request's scope database, and `StartSession()` with no store resolves one from `SESSION_DRIVER`, so no lazy wrappers are needed.
- Current actor: `user()`, `id()`, `check()`, `via_remember()`, `set_current_user()`, `with_user()`, `redirect_intended()`, `queue_auth_cookie()`, `apply_pending_auth_cookies()`.
- Events: `Attempting`, `LoggedIn`, `LoggedOut`, `LoginFailed`, `LoginThrottled`, `PasswordReset`, `Verified`.
- Policies (fail-closed): `Ability[U]`, `GuestAbility[U]`, `Decision`, `allow()`, `deny()`, `deny_with_status()`, `deny_as_not_found()`, `await check_ability()`, `await authorize()`, `await allows()`, `await denies()`.
- Password reset: `PasswordBroker`, `create_password_reset_tokens_table`, `hash_reset_token`.

**Policies.** `Ability(fn, *, user_type=None, allow_guest=False, name=None)` wraps `fn(user, *args)` (sync or async) returning `Decision | bool` (anything else is a `TypeError`); `*args` are the extra arguments given to `authorize()`. Guests (`user()` is `None`) are denied before `fn` runs unless the ability is a `GuestAbility` (then `fn` gets `None`); a `user_type` mismatch is denied too. Pass `user=` to check someone other than the current user. Every check is async, so **always `await` it**:

```python
from karu.auth import Ability, Decision, authorize, deny_as_not_found


def _update_post(user: User, post: Post) -> Decision | bool:
    return post.author_id == user.id or deny_as_not_found()


update_post = Ability(_update_post, user_type=User)


async def update(r: Request) -> Response:
    post = await Post.find_or_fail(r.path_int("id"))
    await authorize(update_post, post)  # 403 / 404 per the Decision
    if await allows(update_post, post):  # bool checks: await allows()/denies()
        ...
```

A missing `await` fails closed: `authorize(...)` returns an awaitable that registers itself on the request, and if the handler (or route middleware) returns without awaiting it the request becomes a `500` in every environment (`X-Karu-Reason: authorization-not-awaited`; the error is reported, and the exception rolls back a surrounding transaction). Using an un-awaited `allows()` / `denies()` as a bool raises `TypeError`, and outside a request an un-awaited check emits a `RuntimeWarning` when collected. A handler that *returns* an un-awaited coroutine (`return disk_download(...)`) gets a `500` naming the missing `await`.

**Password resets.** `PasswordBroker(db, users, hasher, *, table="password_reset_tokens", expires_seconds=3600, on_send_reset=None, clock=None, events=None)`. `await broker.send_reset_link(email, url_builder=None) -> bool` stores a SHA-256 hashed single-use token (returns `False` for an unknown email; answer the same either way) and calls `on_send_reset(user, raw_token, reset_url)` (sync or async; `reset_url` is `url_builder(raw_token)` or `""`), which is where you send the mail. `await broker.reset(email, raw_token, new_password) -> bool` checks expiry and the digest, hashes the new password, consumes the token and dispatches `PasswordReset` when `events=` is set. Build the broker per request (`PasswordBroker(r.app.db, app_users, r.app.hasher, on_send_reset=...)`).

**Token / header auth with `via()`.** `via(resolver)` builds `ViaGuard` middleware from `resolver(request) -> user | None` (sync or async). A non-`None` result is bound as the current user (`auth.user()` / `auth.id()` / `auth.check()`); `None` means `401` (`unauthenticated`). `.optional()` lets guests through, `.or_session(guard)` falls back to a `SessionGuard`, and `ViaGuard((r1, r2))` tries several resolvers. Karu has no built-in personal-access-token store (Sanctum): keep tokens hashed (`hashlib.sha256` of a `secrets.token_urlsafe()` value) in your own table and look them up in the resolver:

```python
async def api_token_user(r: Request) -> ApiPrincipal | None:
    raw = r.headers.get("authorization", "").removeprefix("Bearer ").strip()
    if not raw:
        return None
    digest = hashlib.sha256(raw.encode()).hexdigest()
    row = await r.app.db.table("api_tokens").where("token_hash", digest).first()
    return ApiPrincipal(id=row["user_id"], abilities=row["abilities"]) if row else None


router.middleware(via(api_token_user)).group(api_routes)  # ApiPrincipal only needs an `id`
```

`auth.id()` returns the principal's `auth_id()`, else its `int`/`str` `id` attribute, so token principals and `set_current_user()` guests need not implement the whole `Authenticatable` protocol; a bound principal with neither raises `TypeError` instead of returning `None` (so per-user rate-limit or cache keys never collapse into one shared bucket).
- Email verification: `MustVerifyEmail`, `signed_verification_url`, `send_verification_email`, `verify_email_request`.
- Hashing helpers: `hash_email`, `hash_remember_token`, `hash_throttle_key`.

> **`Authenticatable.remember_token()` vs dataclass column name:** Because `Authenticatable` defines a method named `remember_token(self) -> str | None`, a `@model.dataclass` `User` cannot also declare a field named `remember_token`. Name the field `remember_token_hash: Annotated[str | None, model.hidden(name="remember_token")] = None`, pass `remember_token_col="remember_token"` (the default) to `ModelUsers`, and implement `def remember_token(self) -> str | None: return self.remember_token_hash` and `def set_remember_token(self, token: str | None) -> None: self.remember_token_hash = token`.
>
> **HTML redirects vs JSON `401` on `Authenticate`:** `Authenticate` returns `401` JSON when `r.expects_json()` is true (including requests with `Accept: */*`, the `httpx` / `TestClient` default) and redirects to `redirect_to` when `Accept: text/html` is sent.

## Social OAuth2 (`karu.auth.social`)

Register providers on `Options(social_providers={...})` and access via `app.social`:

- Providers: `GitHubProvider`, `GoogleProvider`, `MicrosoftProvider`.
- Core types: `SocialManager`, `OAuthConfig`, `OAuthError`, `OAuthProvider`, `SecretStr`, `SocialUser`, `validate_oauth_url`, `PENDING_LOGIN_SESSION_KEY`.
- `OAuthProvider` automatically routes outbound token/userinfo requests through an active `HttpFake` when `transport=None`.
- `OAuthError` uses HTTP `400` by contract (including state/replay/binding mismatches); catch `OAuthError` and re-raise `karu.web.ForbiddenError` if you want `403`.
- When a token response includes `id_token`, `OAuthProvider` fails closed unless `id_token_verifier` is supplied (or `allow_unverified_id_token=True` is explicitly passed for direct-TLS or testing token endpoints).
