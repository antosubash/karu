# Karu Framework Security Review

Audit baseline: `fix/sample-app-dx-ux-hardening` (`77a7110`, stacked on PR #30).
Verified through static code review across all framework subsystems and end-to-end adversarial test suites in two security-focused sample apps (`vault-docs` and `webhook-relay`).

---

## Summary of Findings

| ID | Severity | Area | Summary | Status |
|---|---|---|---|---|
| SEC-01 | HIGH | Edge / Proxy / Throttle | `TRUSTED_PROXIES` defaults to `("*",)` (trust-all), enabling IP spoofing, rate-limit bypass, and forwarded-header forgery | Fixed |
| SEC-02 | HIGH | Storage | Cross-disk signed storage URL replay/confusion (`_canonical_payload` omits `url_prefix`/disk scope) | Fixed |
| SEC-03 | HIGH | Auth / Social OAuth | `GitHubProvider` accepts unverified primary email addresses from `/user/emails` | Fixed |
| SEC-04 | HIGH | Reverb / WebSockets | `reverb.serve()` silently swallows middleware rejections (`Authenticate`, `ViaGuard`, `Throttle`, `RequireVerifiedEmail`) and accepts the WebSocket | Fixed |
| SEC-05 | HIGH | Core / Boot | Production boot accepts Karu's hardcoded public testing `APP_KEY` (and does not warn on `APP_DEBUG=true` in production) | Fixed |
| SEC-06 | HIGH | Process | `karu.process.pipe()` and `pool()` silently invoke `/bin/sh -c` on bare string steps | Fixed |
| SEC-07 | MEDIUM | WebSockets / CORS | `CORS_ALLOWED_ORIGINS=*` silently disables WebSocket Origin (CSWSH) protection | Fixed |
| SEC-08 | MEDIUM | Auth / Passwords | `PasswordBroker.reset()` and `SessionGuard.update_password()` do not rotate `remember_token` | Fixed |
| SEC-09 | MEDIUM | Sessions / Auth | `DatabaseSessionStore` silently drops non-numeric/UUID `user_id`s (`BIGINT` schema + digit-only coercion), breaking `logout_other_devices()` | Fixed |
| SEC-10 | MEDIUM | Reverb / WebSockets | Unbounded WebSocket frame size and channel subscriptions per connection in Reverb | Fixed |
| SEC-11 | MEDIUM | Validation / Uploads | `FileRule(extensions=...)` bypassed on empty filename with non-empty body, plus unbounded full-file read before `max_bytes` check | Fixed |
| SEC-12 | MEDIUM | Cache / UnitScope | `cache.flexible()` background SWR refresh inherits the triggering request's `UnitScope` and active DB transaction (`_tx_scope`) | Fixed |
| SEC-13 | MEDIUM | Logging / Errors | Log scrubber and debug error pages do not redact URL userinfo credentials (`scheme://user:pass@host`), and debug pages skip inline secret scrubbing | Fixed |
| SEC-14 | LOW | Middleware / Cookies | `SecurityHeaders` omits default `Referrer-Policy` and optional `HSTS`; `Cookie` allows `SameSite=None` without `Secure=True` | Fixed |
| SEC-15 | LOW | HTTP Client | `httpclient.Client` exposes `_headers`/`_auth` in `repr()`, lacks optional `max_response_bytes`, and leaks `Authorization`/`BasicAuth` credentials to cross-origin absolute URLs when `base_url` is set | Fixed |
| SEC-16 | LOW | Auth / Process | `SocialUser.__repr__()` leaks `access_token`/`refresh_token`, and `PendingProcess.__repr__()` leaks `_env` and `_input` stdin | Fixed |

---

## Detailed Findings

### SEC-01 (HIGH): Default `TRUSTED_PROXIES=("*",)` Enables IP Spoofing and Rate-Limit Bypass
- **Locations:** `config/models.py`, `web/kernel.py`, `reverb/commands.py`, `_boot_lifecycle.py`, `_starter_template/.env.example`, `scaffold/_ssr_template.py`
- **Impact:** Any direct client can forge `X-Forwarded-For`, `X-Forwarded-Proto`, and `X-Forwarded-Host` to bypass `Throttle` / `SessionGuard.attempt_throttled()`, spoof HTTPS (`r.is_secure`), and poison host-derived URLs.
- **Remediation:** Default `ServerConfig.trusted_proxies` and `Kernel` fallback to `()` (fail-closed). If `TRUSTED_PROXIES=*` is explicitly configured in production, emit a warning via `app.logger`. Document `TRUSTED_PROXIES` in starter/SSR `.env.example`.

### SEC-02 (HIGH): Cross-Disk Signed Storage URL Replay / Confusion
- **Locations:** `storage/signing.py`, `storage/local.py`, `storage/memory.py`, `storage/routes.py`
- **Impact:** Signed `GET` or `PUT` URLs generated for one disk (e.g., `/storage/public/doc.txt`) replay validly against another mounted disk (e.g., `/storage/private/doc.txt`) because `_canonical_payload()` omits `url_prefix`/disk scope.
- **Remediation:** Bind normalized `url_prefix` in `_canonical_payload()` and pass `self._url_prefix` to both `sign_storage_request()` and `verify_storage_request()` (validated against the mounted route prefix in `mount_storage_routes`).

### SEC-03 (HIGH): `GitHubProvider` Accepts Unverified Primary Email Addresses
- **Locations:** `auth/social/providers.py`, `auth/social/oauth.py`
- **Impact:** Account takeover when apps link accounts by `SocialUser.email` if an attacker sets a victim's email as their unverified GitHub primary email.
- **Remediation:** Require `item.get("verified") is True` when selecting the primary email from `/user/emails`, and expose `email_verified: bool | None = None` on `SocialUser`.

### SEC-04 (HIGH): `reverb.serve()` Silently Swallows Middleware Rejections
- **Locations:** `reverb/handshake.py`, `reverb/protocol.py`, `web/websocket.py`
- **Impact:** `Authenticate`, `ViaGuard`, `Throttle`, and `RequireVerifiedEmail` rejections (`HttpError` or 302 redirect) are ignored before `ws.accept()`, allowing unauthenticated or rate-limited clients to open WebSockets.
- **Remediation:** Track whether middleware ran `_terminal` cleanly; on `HttpError` or non-2xx/redirect response, `reverb.serve()` closes the WebSocket with `1008` before `ws.accept()` and aborts, while direct `authenticate_websocket()` callers raise `HandshakeRejectedError` which `web/websocket.py`'s `handle_websocket()` catches to close `1008` without error-reporting.

### SEC-05 (HIGH): Production Boot Accepts Hardcoded Testing `APP_KEY`
- **Locations:** `_boot_runtime.py`, `config/env.py`
- **Impact:** Deploying with Karu's public testing `APP_KEY` allows forging signed URLs, cookies, and sessions and decrypting `Encrypted[T]` columns. Leaving `APP_DEBUG=true` in production exposes debug tracebacks.
- **Remediation:** Reject `TESTING_DEFAULT_APP_KEY` in `cfg.app.key` and `cfg.app.previous_keys` when `is_production_env(cfg.app.env)` is true with `StartupError`; emit a warning via `app.logger` (structlog or stdlib logger) when `APP_DEBUG=true` in production.

### SEC-06 (HIGH): `karu.process.pipe()` and `pool()` Silently Invoke `/bin/sh -c`
- **Locations:** `process/pipeline.py`
- **Impact:** Passing a bare `str` step to `pipe()` or `pool()` silently executes via `create_subprocess_shell()`, risking OS command injection (inconsistent with `PendingProcess.run()`).
- **Remediation:** Reject bare `str` in `_coerce_step()` with `TypeError`, requiring argv sequences or explicit `PipeStep(..., is_shell=True)` / `Pipe.shell(...)` / `Pool.shell(...)`.

### SEC-07 (MEDIUM): `CORS_ALLOWED_ORIGINS=*` Disables WebSocket Origin Protection
- **Locations:** `web/_ws_origin.py`
- **Impact:** A public read-only API setting `CORS_ALLOWED_ORIGINS=*` silently disables CSWSH `Origin` validation for all WebSocket endpoints.
- **Remediation:** Never import `"*"` from `cfg.cors.allowed_origins` into `allowed_ws_origins()`; honor `"*"` only when explicitly set in `cfg.broadcast.allowed_origins`.

### SEC-08 (MEDIUM): Password Reset and Password Update Do Not Rotate `remember_token`
- **Locations:** `auth/passwords.py`, `auth/guard.py`
- **Impact:** Compromised `karu_remember` cookies remain valid after `PasswordBroker.reset()` or `SessionGuard.update_password()`.
- **Remediation:** Rotate `remember_token` via `update_remember_token(user, secrets.token_urlsafe(32))` inside both flows.

### SEC-09 (MEDIUM): `DatabaseSessionStore` Drops Non-Numeric / UUID `user_id`s
- **Locations:** `session/database.py`
- **Impact:** UUID `user_id`s are coerced to `None` on write and rejected by Postgres `BIGINT` schema, silently breaking `SessionGuard.logout_other_devices()`.
- **Remediation:** Use `string("user_id", 128).nullable().index()` in `create_sessions_table()` and normalize `str(user_id)` consistently in `write()` and `invalidate_user_sessions()`.

### SEC-10 (MEDIUM): Unbounded Reverb WebSocket Frame Size and Channel Subscriptions
- **Locations:** `reverb/protocol.py`, `reverb/hub.py`
- **Impact:** A single WebSocket client can exhaust memory with multi-megabyte frames or unlimited `karu:subscribe` channel creations.
- **Remediation:** Enforce configurable `max_frame_bytes` (default 64 KiB, close `1009`) and `max_channels_per_connection` (default 100, emit `karu:error`).

### SEC-11 (MEDIUM): `FileRule` Empty-Filename Extension Bypass & Unbounded Pre-Check Read
- **Locations:** `validation/_rules_file.py`
- **Impact:** Multipart uploads with `filename=""` and non-empty body bypass `FileRule(extensions=...)`; `_read_upload()` reads the entire upload into RAM before checking `max_bytes`.
- **Remediation:** Enforce `self._extensions` regardless of empty filename; check `value.size` or read at most `max(max_bytes + 1, SNIFF_BYTES)` bytes when `max_bytes` is set, then `seek(0)`.

### SEC-12 (MEDIUM): `cache.flexible()` Background Refresh Inherits Request `UnitScope` and `_tx_scope`
- **Locations:** `cache/repository.py`
- **Impact:** Detached SWR refreshes inherit the triggering request's `Request`, authenticated user, and active DB transaction, risking cross-user cache poisoning and transaction races.
- **Remediation:** Run `_refresh()` via `asyncio.create_task(_refresh(), context=create_background_context(unit))` (or `snapshot_for_finish()` when no unit is active).

### SEC-13 (MEDIUM): Unredacted URL Userinfo Credentials in Log Scrubber and Debug Error Pages
- **Locations:** `log/scrubber.py`, `web/errors.py`
- **Impact:** DSN/URL passwords (`postgresql://user:pass@host/db`, `redis://:pass@host`) leak into logs and debug error pages; debug pages also skip inline Bearer/Basic/query-secret scrubbing.
- **Remediation:** Add URL-userinfo redaction to `_scrub_string()` in `log/scrubber.py` and invoke `scrub_value()` inside `web/errors.py`'s `_scrub_secret_text()`.

### SEC-14 (LOW): `SecurityHeaders` Defaults and `Cookie` `SameSite=None` Validation
- **Locations:** `middleware/security.py`, `cookie/cookie.py`
- **Impact:** `SecurityHeaders()` omits `Referrer-Policy` by default and has no HSTS option; `Cookie` accepts `samesite="none"` with `secure=False`.
- **Remediation:** Default `referrer_policy="strict-origin-when-cross-origin"`, add optional `hsts: str | None = None` emitted only when `r.is_secure`, and reject `samesite="none"` with `secure=False` in `Cookie.__post_init__`.

### SEC-15 (LOW): `httpclient.Client` Credential `repr()`, Cross-Origin Auth Leakage, and Unbounded Response Size
- **Locations:** `httpclient/client.py`, `httpclient/_helpers.py`, `httpclient/response.py`
- **Impact:** `repr(Client)` prints `_headers` and `_auth`; calling `.get("https://other-origin/...")` on a `base_url` client forwards `Authorization` / `BasicAuth` credentials to the third-party host; responses have no optional byte cap.
- **Remediation:** Mark `_headers` and `_auth` with `repr=False`; strip `Authorization`/`Proxy-Authorization`/`Cookie` and `_auth` when an absolute URL has a different `(scheme, host, port)` than `base_url`; add optional `max_response_bytes`.

### SEC-16 (LOW): `SocialUser` and `PendingProcess` Credential Leakage in `repr()`
- **Locations:** `auth/social/oauth.py`, `process/runner.py`
- **Impact:** `repr(SocialUser)` prints `access_token` and `refresh_token`; `repr(PendingProcess)` prints `_env` and `_input`.
- **Remediation:** Mark `access_token`/`refresh_token` on `SocialUser` and `_env`/`_input` on `PendingProcess` with `repr=False`.

---

## Verified Strong Invariants
- HKDF-SHA256 + AES-256-GCM AAD encryption, `APP_PREVIOUS_KEYS` rotation, Argon2id bounded executor + timing-safe `dummy_check()`, 256-bit session IDs with regeneration on login/remember-me, constant-time CSRF.
- Raw ASGI byte HMAC-SHA256 signed URLs rejecting duplicate parameters; POSIX `dir_fd` + `O_NOFOLLOW` storage path traversal defense + `SANDBOX_CSP` + `nosniff`.
- Zero `pickle`/`marshal`/dynamic imports in queue/cache/sessions; strict SQL identifier/JSON-path validation; owner-checked Redis Lua locks; mail CRLF/NUL header guards; `SecretStr`/`Encrypted[T]` fail-closed JSON serialization; `html_safe_json_dumps`; PKCE S256 + single-use OAuth state.
