---
name: validation-and-auth
description: Implement Karu validation, Precognition, sessions, CSRF, cookie encryption, cache/Redis, rate limiting, hashing, and auth/OAuth2 flows.
---

# Validation, Security, and Auth

Locate the bundled guide for exact exports and env vars:

```bash
uv run python main.py docs:search "validation"
uv run python -c "from karu.docs import docs_dir; print(docs_dir())"
```

Read `validation-and-security.md` inside `docs_dir()` (`karu.docs`). For sign-up, login, email verification and password reset, don't write your own: `karu new --auth` makes them, and `authentication.md` there says how they work and how to add them to an existing app.

## Validation (`karu.validation`)

Pydantic v2 facade with async database rules, secret scrubbing, and Precognition:

```python
from pydantic import BaseModel
from karu.validation import Unique, field, validate_request


class CreateUser(BaseModel):
    email: str
    name: str


data = await validate_request(request, CreateUser, field("email", Unique("users", "email")))
```

- Core: `validate`, `validate_request`, `ValidationError`, `field`, `Rule`, `FieldRule`, `ValidationContext`, `Custom`, `FieldError`.
- Rules are `check(value, ctx)` objects or plain `(value)` / `(value, ctx)` callables (sync or async) returning `None`/`True` or an error string/list. They see **raw** submitted values; `ctx.parsed(value)` gives the model's declared type. `Exists`/`Unique` coerce numeric form strings automatically.
- Model hooks: `authorize(request) -> bool`, `rules() -> list[FieldRule]`, `messages()` (`"<field>.<pydantic type>"` keys), `labels()`. In `@model_validator`, `raise FieldError("lines", "...")` to report under a field instead of `__root__`.
- Uploads: annotate `file: UploadedFile` (no `arbitrary_types_allowed`), validate with `FileRule(max_bytes=..., mimes=(...), extensions=(...))` / `ImageRule`; `UploadFile` is re-exported.
- Built-in rules: `Email`, `Unique`, `Exists`, `Password`, `CurrentPassword`, `Confirmed`, `Contains`, `Distinct`, `In`, `NotIn`, `MinLen`, `MaxLen`, `RequiredIf`, `RequiredWithout`, `FileRule`, `ImageRule`, `sniff_mime`.
- **Omitted vs explicit `null`:** Declare `nickname: str | MISSING | None = MISSING`, with `MISSING` from `pydantic`, and compare with `is MISSING`.
- **Precognition:** Both `HandlePrecognition` middleware **and** `.precognitive()` on the route are required (`is_precognition_request()` checks both route opt-in and the `Precognition: true` request header). `HandlePrecognition` alone does not enable Precognition (`parse_validate_only`, `filter_precognition_errors`, `precognition_success_response`).
- Secret scrubbing: `DEFAULT_DONT_FLASH`, `model_dont_flash`, `scrub_old_input`.

## Sessions, CSRF & Encrypted Cookies (`karu.session`)

Wire `StartSession()` on your `web` stack middleware. When `store=None` (the default), `StartSession()` lazily resolves the store from `SESSION_DRIVER` (`cookie`, `database`, `memory`, `file`, or `redis`), or you can pass an explicit store / `options.session_store`. Typical order:

```python
(
    EncryptCookies(),
    StartSession(),
    InertiaMiddleware(render_errors=True),
    SetLocale(),  # karu.i18n; after a middleware that signs the user in
    ValidateCSRFToken(),
)
```

- Session helpers: `Session` (`session[key] = value`, `session.get(key)`, `session.token()`), `current_session`, `generate_session_id`, `is_valid_session_id`.
- Stores: `CookieSessionStore(encrypter)` (default convention), `DatabaseSessionStore` (`create_sessions_table`), `FileSessionStore`, `MemorySessionStore`, `RedisSessionStore`.
- CSRF mismatches fail closed with HTTP `419` and `X-CSRF-Error: token-mismatch` (`CSRFTokenMismatchError`); `X-Karu-Reason: csrf-session-missing` means no session cookie came back (check `SESSION_SECURE_COOKIE` over http).
- In debug/testing mode every guard response also carries `X-Karu-Reason: <code>` (e.g. `csrf-token-mismatch`, `inertia-version-mismatch`, `unauthenticated`, `forbidden`, `throttled`); see `http-and-routing.md`. Send `Accept: application/json` to get status codes instead of redirects.
- Respect `MAX_COOKIE_HEADER_BYTES` (4096B) and `SESSION_SECURE_COOKIE` (defaults to `True`).

## Cache (`karu.cache`) & Redis (`karu.redis`)

Access `app.cache` (`CacheManager`). Repositories provide:

- CRUD & compute: `get`, `many`, `pull`, `has`, `put`, `put_many`, `add`, `compare_and_swap`, `touch`, `increment`, `decrement`, `forget`, `flush`, `prune`, `remember`, `remember_forever`.
- Stale-while-revalidate: `flexible(key, fresh_ttl, stale_ttl, factory)`.
- Per-request/scope memoization: `MemoRepository` (`memo`).
- Atomic locks: `lock(name, seconds=10.0, owner=None)`, `restore_lock`, `force_release_lock` (`AtomicLock`, `LockTimeoutError`).
- Stores: `MemoryStore`, `FileStore`, `DatabaseStore` (`create_cache_tables`), `DiscardStore`, `FailoverStore`, `ManyStore`, `EnvelopeStore`, plus `RedisCacheStore` / `RedisSessionStore` in `karu.redis` (requires `karu[redis]`).
- Commands: `cache:clear [store]`, `cache:prune [store]` (always registered; database stores require the DB extra / `sqlalchemy`).

## Rate Limiting (`karu.rate`) & Hashing (`karu.hash`)

- **Rate limiting:** `Throttle(max_attempts=5, decay_seconds=60.0)` uses fixed windows, counted by signed-in user when it comes after `Authenticate()`, else by IP network (`request.ip_network`), or by a custom `key_fn`. Also exports `RateLimiter`, `Limit`, `Quota`, `TooManyAttemptsError`.
- **Password hashing:** `app.hasher` (`Hasher`) defaults to Argon2id via `argon2-cffi` on a bounded concurrency pool (`make`, `check`, `needs_rehash`, `dummy_check`, `close`). Install `karu[bcrypt]` for bcrypt. Enforce `PasswordRule` and `MAX_PASSWORD_BYTES`.

## Auth, Policies & OAuth2 (`karu.auth`, `karu.auth.social`)

- **Authentication standard:** Declare users once via `Options(users=ModelUsers(User, remember_token_col="remember_token_hash"))` — shared by `Authenticate()`, `request.app.session_guard`, WebSockets, `karu-contrib[admin]`, `karu-contrib[pages]`, and `karu-contrib[teams]`. Structure auth endpoints as resource handlers (`registrations`, `sessions`, `email_verifications`, `password_resets`; see `authentication.md`), throttle every auth route (`Throttle(5, 60)`, five requests a minute), and verify password logins with `attempt_throttled()`.
- **Teams and roles (`karu-contrib[teams]`):** name the roles in `app/roles.py`. `can(...)` asks for a role in the whole app, `team_can(...)` in the current team (`InTeam()` after `Authenticate()`). Only `TeamOwned` models are limited to the team by `db.session()`; name the team yourself in raw SQL, `db.table()`, search, files, cache keys and channels (see `validation-and-security.md`).
- Guards & middleware: `SessionGuard`, `ViaGuard`, `via(...)`, `Users`, `ModelUsers`, `Authenticatable`, `MustVerifyEmail`, `Authenticate`, `RedirectIfAuthenticated`, `RequireVerifiedEmail`.
- API tokens: a migration with `create_api_tokens_table(schema, users_table="users")`, `via(api_token)` with a `Throttle` on both sides, `RequireTokenScopes("orders:read")`, `app.api_tokens.create(name, user=user, scopes=[...], expires_in=...)`, `auth.current_token()`, and `client.acting_as(user, scopes=[...])` in tests. Never write your own token table. See "API tokens" in `validation-and-security.md`.
- Log users in with `request.app.session_guard.attempt_throttled(...)` or `.login(request, user)`; setting `session.user_id` logs nobody in. A login counts only for guards of the same user class, and ends when the password hash changes.
- `logout()` also cancels remember cookies on other devices, `logout_current_device()` doesn't, and `logout_other_devices(request, current_password)` keeps only this login. With `SESSION_DRIVER=cookie` a copied cookie survives a logout; use a server-side driver when that matters. Call `karu.broadcast.disconnect_user(user)` after manual session invalidation, password hash updates, or account deletion.
- Store email addresses in lower case, and lower them in the form with `StringConstraints(to_lower=True)`, so that `Unique` compares what is stored.
- **`Authenticatable.remember_token()` collision:** Because `remember_token` is a method on `Authenticatable`, declare `remember_token_hash: Mapped[str | None] = mapped_column("remember_token", info=orm.HIDDEN, default=None)` and expose `def remember_token(self) -> str | None: return self.remember_token_hash`.
- **`Authenticate` JSON vs HTML:** `TestClient` sends `Accept: */*` by default (returning `401` JSON); use `client.as_browser()` when asserting redirects to `/login`.
- Current actor helpers: `require_user(User)` (the signed-in user, or a 401), `user()`, `id()`, `check()`, `via_remember()`, `set_current_user()`, `with_user()`, `redirect_intended()`.
- Policies (fail-closed): `Ability[U]`, `GuestAbility[U]`, `Decision`, `allow()`, `deny()`, `deny_with_status()`, `deny_as_not_found()`, and the async checks `await check_ability()`, `await authorize(ability, *args)`, `await allows()`, `await denies()`. Always `await` them: an un-awaited `authorize()` fails the request closed with a `500` (`authorization-not-awaited`), and an un-awaited `allows()` used as a bool raises `TypeError`. `Ability(fn)` calls `fn(user, *args)` returning `Decision | bool`. `auth.id()` reads `auth_id()` or `id` from any bound principal (e.g. a `via()` token owner).
- Password reset & verification (queue both mails, with `make_password_reset_sender(app.mail, queue=True)` and `make_verification_sender(app.mail, queue=True)`): `PasswordBroker`, `create_password_reset_tokens_table`, `signed_verification_url`, `send_verification_email`, `verify_email_request`.
- Social OAuth2 / OIDC (`karu.auth.social`, needs `karu[social]`): Register `GitHubProvider`, `GoogleProvider`, `MicrosoftProvider`, or generic `OIDCProvider` (with `.well-known/openid-configuration` discovery) on `Options(social_providers={...})` and access via `app.social` (`SocialManager`, `OAuthConfig`, `OAuthError`, `SocialUser`, `OIDCDiscovery`, `validate_oauth_url`). A custom `OAuthProvider` whose provider returns an `id_token` must set `jwks_url` and `issuers`.
