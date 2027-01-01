"""Optional site-wide password gate middleware for staging and pre-launch deployments."""

from __future__ import annotations

import hashlib
import hmac
import math
from collections.abc import Awaitable, Callable, Sequence
from html import escape
from typing import Any, Literal
from urllib.parse import urlencode, urlsplit

from starlette.datastructures import MutableHeaders

from karu import dates as karu_dates
from karu._internal.callables import await_if_needed
from karu._internal.errors import BadRequestError
from karu._internal.hostpattern import parse_origin
from karu._internal.json import SecretStr
from karu._internal.protocols import EncrypterProtocol
from karu._internal.routepattern import normalize_path, normalize_uri
from karu._internal.scope import get_attr_without_masking
from karu._internal.security_log import log_security
from karu.cookie import (
    Cookie,
)
from karu.cookie import decrypt as decrypt_cookie
from karu.cookie import encrypt as encrypt_cookie
from karu.cookie import new as cookie_new
from karu.middleware.base import Next
from karu.rate.limiter import RateLimiter, clamp_decay
from karu.web.form import match_path_patterns
from karu.web.redirect import is_safe_redirect, redirect
from karu.web.request import Request
from karu.web.response import Response, json_response

__all__ = ["DEFAULT_SITE_LOCK_EXEMPT", "SiteLock"]

type SecretSource = (
    str
    | SecretStr
    | Callable[[Request], str | SecretStr | Awaitable[str | SecretStr | None] | None]
    | None
)
type EnabledSource = bool | Callable[[Request], bool | Awaitable[bool]] | None
type _CredentialKind = Literal["hash", "plain"]

DEFAULT_SITE_LOCK_EXEMPT: tuple[str, ...] = ("/up", "/ready", "/_karu/")
_HASH_PREFIXES: tuple[str, ...] = ("$argon2", "$2a$", "$2b$", "$2y$")
_COOKIE_VERSION = "v1"

_LOCKED_HEADERS: dict[str, str] = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "X-Robots-Tag": "noindex, nofollow",
}

_ROBOTS_HEAD = '<meta name="robots" content="noindex, nofollow">'

_UNLOCK_STYLE = """
.lock-field{display:grid;gap:.375rem}
.lock-field label{font-size:.875rem;font-weight:600;color:var(--karu-ink,CanvasText)}
.lock-field input{width:100%;min-height:3rem;padding:.625rem .875rem;font:inherit;font-size:1rem;
color:var(--karu-ink,FieldText);background:var(--karu-surface,Field);
border:1px solid var(--karu-field-border,ButtonBorder);
border-radius:calc(var(--karu-radius,.625rem)*1.2)}
.lock-field input[aria-invalid="true"]{border-color:var(--karu-danger,CanvasText)}
.notice p.lock-error{display:flex;align-items:flex-start;gap:.5rem;margin:.25rem 0 0;
font-size:.875rem;line-height:1.4;color:var(--karu-danger,CanvasText)}
.notice p.lock-error svg{flex:none;width:1.125rem;height:1.125rem;margin-top:.125rem}
@media (prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}
"""

_ERROR_ICON = (
    '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.75" '
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<circle cx="10" cy="10" r="8"/>'
    '<line x1="10" y1="6.5" x2="10" y2="10.5"/>'
    '<circle cx="10" cy="13.5" r=".75" fill="currentColor" stroke="none"/>'
    "</svg>"
)


def _unwrap_secret(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, SecretStr):
        return value.get_secret_value()
    reveal = getattr(value, "get_secret_value", None)
    if callable(reveal):
        raw = reveal()
        return raw if isinstance(raw, str) else ""
    return value if isinstance(value, str) else ""


def _credential_fingerprint(kind: _CredentialKind, secret: str) -> str:
    return hashlib.sha256(f"{kind}:{secret}".encode()).hexdigest()[:16]


def _is_hash_value(value: str) -> bool:
    return value.startswith(_HASH_PREFIXES)


def _is_exempt(path: str, exempt_paths: tuple[str, ...]) -> bool:
    if ".." in path.split("/"):
        return False
    for entry in exempt_paths:
        cleaned = entry.strip()
        if not cleaned:
            continue
        if not cleaned.startswith("/"):
            cleaned = f"/{cleaned}"
        if "*" in cleaned:
            if match_path_patterns(path, (cleaned,)):
                return True
        elif cleaned == "/":
            if path == "/":
                return True
        elif cleaned.endswith("/"):
            if path.startswith(cleaned):
                return True
        elif path == normalize_path(cleaned):
            return True
    return False


def _matches_origin(raw_origin: str, expected: tuple[str, str, int]) -> bool:
    if parse_origin(raw_origin) != expected:
        return False
    parts = urlsplit(raw_origin)
    return not (parts.path or parts.query or parts.fragment)


def _is_same_origin(request: Request) -> bool:
    """Enforce Fetch Metadata / Origin / Referer same-origin checks on unlock POST."""
    from karu.session._csrf import CSRF_SKIP_SCOPE_KEY

    if isinstance(request.scope, dict) and request.scope.get(CSRF_SKIP_SCOPE_KEY) is True:
        return True
    expected = parse_origin(request.root)
    if expected is None:
        return False

    sites = request.headers.getlist("sec-fetch-site")
    origins = request.headers.getlist("origin")
    referers = request.headers.getlist("referer")

    if sites:
        if len(sites) != 1 or sites[0].strip().lower() != "same-origin":
            return False
        if origins:
            if len(origins) != 1:
                return False
            raw_origin = origins[0].strip()
            # Referrer-Policy: no-referrer causes browsers to send Origin: null on same-origin
            # form POSTs while still sending the forbidden Sec-Fetch-Site: same-origin header.
            if raw_origin.lower() != "null" and not _matches_origin(raw_origin, expected):
                return False
        return True

    if origins:
        return len(origins) == 1 and _matches_origin(origins[0].strip(), expected)

    if referers:
        return len(referers) == 1 and parse_origin(referers[0].strip()) == expected

    return False


def _request_target(request: Request) -> str:
    if request.query_string:
        return f"{request.path}?{request.query_string}"
    return request.path


def _resolve_encrypter(request: Request) -> EncrypterProtocol:
    app = request.app
    enc = get_attr_without_masking(app, "encrypter") if app is not None else None
    if not isinstance(enc, EncrypterProtocol):
        raise RuntimeError("SiteLock requires an active Encrypter (set APP_KEY).")
    return enc


def _resolve_limiter(request: Request) -> RateLimiter:
    app = request.app
    limiter = get_attr_without_masking(app, "rate_limiter") if app is not None else None
    if limiter is None:
        raise RuntimeError("SiteLock requires an active RateLimiter on app.rate_limiter.")
    return limiter


class SiteLock:
    """Site-wide shared-password gate for staging, preview, and pre-launch deployments.

    Mount outermost on ``stacks.global_`` so locked sites hide application routes, auth redirects,
    and API payloads behind a single password prompt. Off by default when no password/hash is set
    (unless ``enabled=True``, which fails closed).
    """

    def __init__(
        self,
        *,
        password: SecretSource = None,
        password_hash: SecretSource = None,
        setting_key: str | None = None,
        enabled: EnabledSource = None,
        message: str | None = None,
        exempt_paths: Sequence[str] = DEFAULT_SITE_LOCK_EXEMPT,
        cookie_name: str = "karu_site_lock",
        cookie_max_age: int | None = 86400 * 7,
        cookie_secure: bool | None = None,
        max_attempts: int = 5,
        decay_seconds: int | float = 60,
        unlock_path: str = "/_site_lock",
    ) -> None:
        sources = sum(x is not None for x in (password, password_hash, setting_key))
        if sources > 1:
            raise ValueError(
                "Pass at most one of password, password_hash, or setting_key to SiteLock."
            )
        if setting_key is not None and not setting_key.strip():
            raise ValueError("setting_key must be a non-empty string.")
        if cookie_max_age is not None and cookie_max_age <= 0:
            raise ValueError("cookie_max_age must be a positive integer or None.")
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1.")
        if decay_seconds <= 0:
            raise ValueError("decay_seconds must be positive.")

        normalized_unlock = normalize_uri(unlock_path)
        if not normalized_unlock.startswith("/") or normalized_unlock == "/":
            raise ValueError(
                f"unlock_path must be a non-root path starting with '/', got {unlock_path!r}."
            )
        # Validate cookie_name eagerly using Cookie's own validator.
        Cookie(name=cookie_name, value="x")

        self._password = password
        self._password_hash = password_hash
        self._setting_key = setting_key.strip() if setting_key is not None else None
        self._enabled = enabled
        self._message = message
        self._exempt_paths: tuple[str, ...] = tuple(exempt_paths)
        self._cookie_name = cookie_name
        self._cookie_max_age = cookie_max_age
        self._cookie_secure = cookie_secure
        self._max_attempts = int(max_attempts)
        self._decay_seconds = clamp_decay(decay_seconds)
        self._unlock_path = normalized_unlock

    async def _is_enabled(self, request: Request) -> bool | None:
        if callable(self._enabled):
            return bool(await await_if_needed(self._enabled(request)))
        return self._enabled

    async def _resolve_credential(self, request: Request) -> tuple[_CredentialKind | None, str]:
        if self._setting_key is not None:
            app = request.app
            settings = get_attr_without_masking(app, "settings") if app is not None else None
            if settings is None:
                return None, ""
            raw = await settings.get(self._setting_key)
            secret = _unwrap_secret(raw)
            if not secret:
                return None, ""
            return ("hash" if _is_hash_value(secret) else "plain"), secret

        if self._password_hash is not None:
            raw = (
                await await_if_needed(self._password_hash(request))
                if callable(self._password_hash)
                else self._password_hash
            )
            secret = _unwrap_secret(raw)
            return ("hash", secret) if secret else (None, "")

        if self._password is not None:
            raw = (
                await await_if_needed(self._password(request))
                if callable(self._password)
                else self._password
            )
            secret = _unwrap_secret(raw)
            return ("plain", secret) if secret else (None, "")

        return None, ""

    def _safe_next(self, raw: str | None) -> str:
        cleaned = raw.strip() if raw else ""
        if not cleaned or not is_safe_redirect(cleaned):
            return "/"
        if normalize_path(urlsplit(cleaned).path) == self._unlock_path:
            return "/"
        return cleaned

    def _has_valid_cookie(
        self, request: Request, encrypter: EncrypterProtocol, fingerprint: str
    ) -> bool:
        raw_cookie = request.sent_cookies().get(self._cookie_name)
        if not raw_cookie:
            return False
        try:
            plaintext = decrypt_cookie(self._cookie_name, raw_cookie, encrypter)
        except Exception:
            return False
        parts = plaintext.split(":")
        if len(parts) != 3:
            return False
        version, token_fp, exp_raw = parts
        if version != _COOKIE_VERSION:
            return False
        if not hmac.compare_digest(token_fp.encode("ascii", "ignore"), fingerprint.encode("ascii")):
            return False
        try:
            exp = int(exp_raw)
        except ValueError:
            return False
        return not (exp > 0 and exp <= int(karu_dates.now().timestamp()))

    def _build_unlock_cookie(
        self, request: Request, encrypter: EncrypterProtocol, fingerprint: str
    ) -> Cookie:
        exp = (
            int(karu_dates.now().timestamp()) + self._cookie_max_age
            if self._cookie_max_age is not None
            else 0
        )
        payload = f"{_COOKIE_VERSION}:{fingerprint}:{exp}"
        secure = request.is_secure if self._cookie_secure is None else self._cookie_secure
        cookie = cookie_new(
            self._cookie_name,
            payload,
            max_age=self._cookie_max_age,
            path="/",
            secure=secure,
            httponly=True,
            samesite="lax",
        )
        return encrypt_cookie(cookie, encrypter)

    def _unlock_url(self, next_target: str) -> str:
        if next_target == "/":
            return self._unlock_path
        return f"{self._unlock_path}?{urlencode({'next': next_target})}"

    def _render_unlock_page(
        self,
        request: Request,
        *,
        status: int,
        next_target: str,
        error: str | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> Response:
        from karu.i18n._translate import gettext
        from karu.web._page import built_in_page

        title = gettext("Site locked")
        prompt = (
            self._message
            if self._message is not None
            else gettext("Enter the password to continue to this site.")
        )
        label = gettext("Password")
        button_label = gettext("Unlock site")

        invalid_attrs = ' aria-invalid="true" aria-describedby="site-lock-error"' if error else ""
        error_html = (
            f'<p id="site-lock-error" class="lock-error" role="alert">'
            f"{_ERROR_ICON}<span>{escape(error)}</span></p>"
            if error
            else ""
        )
        hidden_next = (
            f'<input type="hidden" name="next" value="{escape(next_target, quote=True)}">'
            if next_target != "/"
            else ""
        )
        content = (
            f"<h1>{escape(title)}</h1>"
            f"<p>{escape(prompt)}</p>"
            f'<form method="post" action="{escape(self._unlock_path, quote=True)}">'
            f"{hidden_next}"
            '<div class="lock-field">'
            f'<label for="site-lock-password">{escape(label)}</label>'
            f'<input id="site-lock-password" name="password" type="password" '
            f'required autocomplete="current-password" autofocus{invalid_attrs}>'
            f"{error_html}"
            "</div>"
            f'<button type="submit">{escape(button_label)}</button>'
            "</form>"
        )
        headers = {**_LOCKED_HEADERS, **(extra_headers or {})}
        return built_in_page(
            title,
            content,
            app=request.app,
            status=status,
            headers=headers,
            style=_UNLOCK_STYLE,
            head=_ROBOTS_HEAD,
        )

    async def _extract_submission(self, request: Request) -> tuple[str, str]:
        try:
            if request.is_json:
                payload = await request.json()
                if isinstance(payload, dict):
                    pw = payload.get("password")
                    nxt = payload.get("next")
                    return (
                        pw if isinstance(pw, str) else "",
                        nxt if isinstance(nxt, str) else "",
                    )
                return "", ""
            if request.content_type in (
                "application/x-www-form-urlencoded",
                "multipart/form-data",
                "",
            ):
                form = await request.form()
                pw = form.get("password")
                nxt = form.get("next")
                return (
                    pw if isinstance(pw, str) else "",
                    nxt if isinstance(nxt, str) else "",
                )
        except (BadRequestError, ValueError):
            return "", ""
        return "", ""

    async def _verify_password(
        self,
        request: Request,
        submitted: str,
        kind: _CredentialKind | None,
        secret: str,
    ) -> bool:
        from karu.hash.hasher import MAX_PASSWORD_BYTES

        if not submitted or kind is None or not secret:
            return False
        if kind == "hash":
            hasher = get_attr_without_masking(request.app, "hasher")
            if hasher is None:
                return False
            return bool(await hasher.check(submitted, secret))
        pw_bytes = submitted.encode("utf-8")
        if len(pw_bytes) > MAX_PASSWORD_BYTES:
            return False
        return hmac.compare_digest(pw_bytes, secret.encode("utf-8"))

    async def _handle_unlock_post(
        self,
        request: Request,
        encrypter: EncrypterProtocol,
        kind: _CredentialKind | None,
        secret: str,
        fingerprint: str | None,
    ) -> Response:
        from karu.i18n._translate import gettext
        from karu.session._encrypt import leave_readable

        wants_json = request.wants_json() or request.expects_json()
        if not _is_same_origin(request):
            if wants_json:
                return json_response(
                    {"error": "Origin mismatch."}, status=403, headers=_LOCKED_HEADERS
                )
            return self._render_unlock_page(
                request,
                status=403,
                next_target=self._safe_next(request.query_params.get("next")),
                error=gettext("Please submit the form from this site."),
            )

        limiter = _resolve_limiter(request)
        rate_key = f"karu:site_lock:{request.ip_network}"
        quota = await limiter.attempt(rate_key, self._max_attempts, self._decay_seconds)
        if not quota.allowed:
            retry_after = max(1, math.ceil(quota.retry_after))
            if await limiter.first_refusal(rate_key, retry_after):
                log_security(
                    request,
                    "site_lock.throttled",
                    limit=quota.limit,
                    retry_after=retry_after,
                )
            headers = {**_LOCKED_HEADERS, "Retry-After": str(retry_after)}
            if wants_json:
                return json_response({"error": "Too many attempts."}, status=429, headers=headers)
            return self._render_unlock_page(
                request,
                status=429,
                next_target=self._safe_next(request.query_params.get("next")),
                error=gettext("Too many attempts. Please wait a moment and try again."),
                extra_headers={"Retry-After": str(retry_after)},
            )

        submitted_pw, submitted_next = await self._extract_submission(request)
        next_target = self._safe_next(submitted_next or request.query_params.get("next"))

        if fingerprint is not None and await self._verify_password(
            request, submitted_pw, kind, secret
        ):
            await limiter.clear(rate_key)
            cookie = self._build_unlock_cookie(request, encrypter, fingerprint)
            leave_readable(self._cookie_name)
            if wants_json:
                return json_response(
                    {"unlocked": True, "redirect": next_target},
                    status=200,
                    headers=_LOCKED_HEADERS,
                ).with_cookie(cookie)
            return redirect(next_target, status=303, headers=_LOCKED_HEADERS).with_cookie(cookie)

        if wants_json:
            return json_response(
                {"error": "Invalid password."}, status=422, headers=_LOCKED_HEADERS
            )
        return self._render_unlock_page(
            request,
            status=422,
            next_target=next_target,
            error=gettext("Incorrect password. Please try again."),
        )

    async def handle(self, request: Request, next: Next) -> Response:
        enabled = await self._is_enabled(request)
        if enabled is False:
            return await next(request)

        kind, secret = await self._resolve_credential(request)
        if enabled is None and kind is None:
            return await next(request)

        if _is_exempt(request.path, self._exempt_paths):
            return await next(request)

        encrypter = _resolve_encrypter(request)
        fingerprint = _credential_fingerprint(kind, secret) if kind is not None else None

        if fingerprint is not None and self._has_valid_cookie(request, encrypter, fingerprint):
            if request.path == self._unlock_path and request.method in ("GET", "HEAD"):
                return redirect(
                    self._safe_next(request.query_params.get("next")),
                    status=302,
                    headers=_LOCKED_HEADERS,
                )
            return await next(request)

        if request.path == self._unlock_path:
            if request.method in ("GET", "HEAD"):
                next_target = self._safe_next(request.query_params.get("next"))
                return self._render_unlock_page(request, status=200, next_target=next_target)
            if request.method == "POST":
                return await self._handle_unlock_post(request, encrypter, kind, secret, fingerprint)
            return Response(
                status=405,
                headers=MutableHeaders({**_LOCKED_HEADERS, "Allow": "GET, HEAD, POST"}),
            )

        if request.is_inertia:
            next_target = (
                self._safe_next(_request_target(request))
                if request.method in ("GET", "HEAD")
                else "/"
            )
            return Response(
                status=409,
                headers=MutableHeaders(
                    {
                        **_LOCKED_HEADERS,
                        "X-Inertia-Location": self._unlock_url(next_target),
                    }
                ),
            )

        if request.wants_json() or request.expects_json():
            return json_response(
                {"error": "Site is locked."},
                status=403,
                headers=_LOCKED_HEADERS,
            )

        next_target = (
            self._safe_next(_request_target(request)) if request.method in ("GET", "HEAD") else "/"
        )
        return self._render_unlock_page(request, status=403, next_target=next_target)
