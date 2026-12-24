"""Hardened OAuth2 base provider with PKCE, single-use pendingLogin binding, and HTTPS checks."""

from __future__ import annotations

import base64
import hashlib
import re
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx

from karu._internal.clock import clock_timestamp
from karu._internal.errors import HttpError
from karu._internal.fakes import resolve_http_transport
from karu._internal.json import SecretStr
from karu._internal.protocols import Clock
from karu.auth.social._security import (
    IdTokenVerifier,
    consume_pending_atomic,
    verify_id_token,
)
from karu.web.redirect import redirect
from karu.web.request import Request
from karu.web.response import Response

__all__ = [
    "PENDING_LOGIN_SESSION_KEY",
    "OAuthConfig",
    "OAuthError",
    "OAuthProvider",
    "SocialUser",
    "decode_provider_json",
    "validate_oauth_url",
]

PENDING_LOGIN_SESSION_KEY = "_oauth_pending_login"
_ERROR_CODE = re.compile(r"[a-z_]{1,64}")


class OAuthError(HttpError):
    """Raised when an OAuth2 redirect, callback binding, or token exchange fails.

    Uses HTTP 400 by contract for all OAuth failures (including state, replay, and
    client binding mismatches). Callers wanting HTTP 403 for state/binding checks
    can catch ``OAuthError`` and re-raise ``karu.web.ForbiddenError``.
    """

    status_code = 400
    default_detail = "OAuth authentication failed."


@dataclass(frozen=True, slots=True)
class OAuthConfig:
    """Per-tenant or static OAuth2 client configuration."""

    client_id: str
    client_secret: SecretStr
    redirect_uri: str
    scopes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SocialUser:
    """Normalized identity payload returned by an OAuth2 provider."""

    id: str
    email: str | None = None
    email_verified: bool | None = None
    name: str | None = None
    avatar: str | None = None
    access_token: str = field(default="", repr=False)
    refresh_token: str | None = field(default=None, repr=False)
    expires_in: int | None = None
    raw: dict[str, Any] = field(default_factory=dict)


def validate_oauth_url(url: str, *, allow_http_for_testing: bool = False) -> str:
    """Enforce HTTPS on OAuth2 endpoints unless allow_http_for_testing=True."""
    parsed = urlsplit(url)
    scheme = parsed.scheme.lower()
    if scheme == "https" and parsed.netloc:
        return url
    if allow_http_for_testing and scheme == "http" and parsed.netloc:
        return url
    raise ValueError(f"OAuth endpoint must use HTTPS, got {url!r}.")


def decode_provider_json(resp: httpx.Response, endpoint: str) -> Any:
    """Decode a provider's response, which may be an HTML error page despite its status."""
    try:
        return resp.json()
    except ValueError as exc:
        raise OAuthError(
            "OAuth {endpoint} endpoint returned invalid JSON.", values={"endpoint": endpoint}
        ) from exc


def _pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


class OAuthProvider:
    """Base OAuth2 authorization-code provider enforcing state/nonce/PKCE/TTL/HTTPS."""

    name: str = "oauth"
    authorize_url: str = ""
    token_url: str = ""
    userinfo_url: str = ""
    default_scopes: tuple[str, ...] = ()
    use_pkce: bool = True

    def __init__(
        self,
        config: OAuthConfig | None = None,
        *,
        pending_ttl: float = 600.0,
        transport: httpx.AsyncBaseTransport | None = None,
        allow_http_for_testing: bool = False,
        clock: Clock | None = None,
        id_token_verifier: IdTokenVerifier | None = None,
        allow_unverified_id_token: bool = False,
    ) -> None:
        self._config = config
        self._pending_ttl = max(30.0, float(pending_ttl))
        self._transport = transport
        self._allow_http = bool(allow_http_for_testing)
        self._clock = clock
        self._id_token_verifier = id_token_verifier
        self._allow_unverified_id_token = bool(allow_unverified_id_token)
        for ep in (self.authorize_url, self.token_url, self.userinfo_url):
            if ep:
                validate_oauth_url(ep, allow_http_for_testing=self._allow_http)

    def _require_config(self) -> OAuthConfig:
        if self._config is None:
            raise OAuthError(
                "OAuth provider '{name}' has no default OAuthConfig.", values={"name": self.name}
            )
        return self._config

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            follow_redirects=False, transport=resolve_http_transport(self._transport), timeout=15.0
        )

    def redirect(self, r: Request, *, scopes: Sequence[str] = ()) -> Response:
        """Initiate the OAuth2 redirect using this provider's default config."""
        return self.redirect_with(r, self._require_config(), scopes=scopes)

    def redirect_with(
        self,
        r: Request,
        cfg: OAuthConfig,
        *,
        scopes: Sequence[str] = (),
    ) -> Response:
        """Initiate OAuth2 redirect using dynamic cfg and bind pendingLogin in session."""
        sess = r.session
        if sess is None:
            raise OAuthError("OAuth redirect requires an active session.")
        validate_oauth_url(self.authorize_url, allow_http_for_testing=self._allow_http)
        validate_oauth_url(cfg.redirect_uri, allow_http_for_testing=self._allow_http)

        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(24)
        pkce_verifier = secrets.token_urlsafe(48)
        now = clock_timestamp(self._clock)
        pending = {
            "provider": self.name,
            "client_id": cfg.client_id,
            "state": state,
            "nonce": nonce,
            "pkce_verifier": pkce_verifier,
            "expires_at": now + self._pending_ttl,
        }
        sess.put(PENDING_LOGIN_SESSION_KEY, pending)

        merged_scopes = tuple(scopes) or cfg.scopes or self.default_scopes
        params: dict[str, str] = {
            "client_id": cfg.client_id,
            "redirect_uri": cfg.redirect_uri,
            "response_type": "code",
            "state": state,
            "nonce": nonce,
        }
        if merged_scopes:
            params["scope"] = " ".join(merged_scopes)
        if self.use_pkce:
            params["code_challenge"] = _pkce_challenge(pkce_verifier)
            params["code_challenge_method"] = "S256"
        return redirect(f"{self.authorize_url}?{urlencode(params)}", status=302)

    async def _consume_pending(self, r: Request, cfg: OAuthConfig) -> dict[str, Any]:
        return await consume_pending_atomic(
            r,
            PENDING_LOGIN_SESSION_KEY,
            self.name,
            cfg.client_id,
            clock_timestamp(self._clock),
            OAuthError,
        )

    async def user(self, r: Request) -> SocialUser:
        """Complete the OAuth2 callback using this provider's default config."""
        return await self.user_with(r, self._require_config())

    async def user_with(self, r: Request, cfg: OAuthConfig) -> SocialUser:
        """Verify and pop pendingLogin, exchange code with PKCE, and fetch SocialUser."""
        validate_oauth_url(self.token_url, allow_http_for_testing=self._allow_http)
        validate_oauth_url(self.userinfo_url, allow_http_for_testing=self._allow_http)
        pending = await self._consume_pending(r, cfg)

        denied = r.query_params.get("error", "")
        if denied:
            # Such as "access_denied" when the person presses Cancel. Anyone can put text here.
            known = denied if _ERROR_CODE.fullmatch(denied) else "unknown error"
            raise OAuthError(
                "The OAuth provider refused the login: {reason}.", values={"reason": known}
            )
        code = r.query_params.get("code", "")
        if not code:
            raise OAuthError("Missing OAuth authorization code.")

        form: dict[str, str] = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": cfg.redirect_uri,
            "client_id": cfg.client_id,
            "client_secret": cfg.client_secret.get_secret_value(),
        }
        if self.use_pkce:
            form["code_verifier"] = str(pending.get("pkce_verifier", ""))

        try:
            async with self._client() as client:
                return await self._exchange(client, form, cfg, pending)
        except httpx.HTTPError as exc:
            raise OAuthError(
                "Could not reach the OAuth provider '{name}'.", values={"name": self.name}
            ) from exc

    async def _exchange(
        self,
        client: httpx.AsyncClient,
        form: Mapping[str, str],
        cfg: OAuthConfig,
        pending: Mapping[str, Any],
    ) -> SocialUser:
        """Trade the authorization code for a token and fetch the user it belongs to."""
        token_resp = await client.post(
            self.token_url,
            data=form,
            headers={"Accept": "application/json"},
        )
        if token_resp.status_code != 200:
            raise OAuthError(
                "OAuth token exchange failed with status {status}.",
                values={"status": token_resp.status_code},
            )
        token_data = decode_provider_json(token_resp, "token")
        if not isinstance(token_data, Mapping):
            raise OAuthError("OAuth token endpoint returned a non-object payload.")
        access_token = str(token_data.get("access_token") or "")
        if not access_token:
            raise OAuthError("OAuth token response missing access_token.")

        if "id_token" in token_data and token_data["id_token"] is not None:
            await verify_id_token(
                token_data["id_token"],
                cfg,
                str(pending.get("nonce", "")),
                clock_timestamp(self._clock),
                OAuthError,
                verifier=self._id_token_verifier,
                allow_unverified=self._allow_unverified_id_token,
            )

        profile = await self._fetch_userinfo(client, access_token)
        user = self._parse_user(profile, token_data)
        if not user.id:
            # Apps look accounts up by this id, so an empty one could match the wrong person.
            raise OAuthError("OAuth userinfo response has no user id.")
        return user

    async def _fetch_userinfo(self, client: httpx.AsyncClient, access_token: str) -> dict[str, Any]:
        resp = await client.get(
            self.userinfo_url,
            headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
        )
        if resp.status_code != 200:
            raise OAuthError(
                "OAuth userinfo request failed with status {status}.",
                values={"status": resp.status_code},
            )
        payload = decode_provider_json(resp, "userinfo")
        if not isinstance(payload, dict):
            raise OAuthError("OAuth userinfo endpoint returned a non-object payload.")
        return payload

    def _parse_user(self, raw: dict[str, Any], token_data: Mapping[str, Any]) -> SocialUser:
        return SocialUser(
            id=str(raw.get("sub") or raw.get("id") or ""),
            email=raw.get("email") if isinstance(raw.get("email"), str) else None,
            email_verified=(
                raw.get("email_verified") if isinstance(raw.get("email_verified"), bool) else None
            ),
            name=raw.get("name") if isinstance(raw.get("name"), str) else None,
            avatar=raw.get("picture") if isinstance(raw.get("picture"), str) else None,
            access_token=str(token_data.get("access_token", "")),
            refresh_token=(
                token_data.get("refresh_token")
                if isinstance(token_data.get("refresh_token"), str)
                else None
            ),
            expires_in=(
                int(token_data["expires_in"])
                if isinstance(token_data.get("expires_in"), int)
                else None
            ),
            raw=raw,
        )
