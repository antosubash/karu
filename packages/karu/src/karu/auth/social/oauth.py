"""Hardened OAuth2 base provider with PKCE, single-use pendingLogin binding, and HTTPS checks."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx

from karu._internal.errors import HttpError
from karu._internal.json import SecretStr
from karu._internal.protocols import Clock
from karu.web.redirect import redirect
from karu.web.request import Request
from karu.web.response import Response

__all__ = [
    "PENDING_LOGIN_SESSION_KEY",
    "OAuthConfig",
    "OAuthError",
    "OAuthProvider",
    "SocialUser",
    "validate_oauth_url",
]

PENDING_LOGIN_SESSION_KEY = "_oauth_pending_login"


class OAuthError(HttpError):
    """Raised when an OAuth2 redirect, callback binding, or token exchange fails."""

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
    name: str | None = None
    avatar: str | None = None
    access_token: str = ""
    refresh_token: str | None = None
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


def _pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _now_ts(clock: Clock | None) -> float:
    return clock.now().timestamp() if clock is not None else time.time()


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
    ) -> None:
        self._config = config
        self._pending_ttl = max(30.0, float(pending_ttl))
        self._transport = transport
        self._allow_http = bool(allow_http_for_testing)
        self._clock = clock
        for ep in (self.authorize_url, self.token_url, self.userinfo_url):
            if ep:
                validate_oauth_url(ep, allow_http_for_testing=self._allow_http)

    def _require_config(self) -> OAuthConfig:
        if self._config is None:
            raise OAuthError(f"OAuth provider {self.name!r} has no default OAuthConfig.")
        return self._config

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            follow_redirects=False,
            transport=self._transport,
            timeout=15.0,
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
        now = _now_ts(self._clock)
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

    def _consume_pending(self, r: Request, cfg: OAuthConfig) -> dict[str, Any]:
        sess = r.session
        if sess is None:
            raise OAuthError("OAuth callback requires an active session.")
        pending = sess.pull(PENDING_LOGIN_SESSION_KEY)
        if not isinstance(pending, Mapping):
            raise OAuthError("Missing or already-consumed OAuth pending login state.")
        if pending.get("provider") != self.name:
            raise OAuthError("OAuth provider mismatch.")
        if pending.get("client_id") != cfg.client_id:
            raise OAuthError("OAuth client_id mismatch.")
        expires_at = pending.get("expires_at")
        if not isinstance(expires_at, (int, float)) or _now_ts(self._clock) > float(expires_at):
            raise OAuthError("OAuth pending login state has expired.")
        expected_state = str(pending.get("state", ""))
        provided_state = r.query_params.get("state", "")
        if not expected_state or not hmac.compare_digest(expected_state, provided_state):
            raise OAuthError("Invalid OAuth state parameter.")
        return dict(pending)

    async def user(self, r: Request) -> SocialUser:
        """Complete the OAuth2 callback using this provider's default config."""
        return await self.user_with(r, self._require_config())

    async def user_with(self, r: Request, cfg: OAuthConfig) -> SocialUser:
        """Verify and pop pendingLogin, exchange code with PKCE, and fetch SocialUser."""
        validate_oauth_url(self.token_url, allow_http_for_testing=self._allow_http)
        validate_oauth_url(self.userinfo_url, allow_http_for_testing=self._allow_http)
        pending = self._consume_pending(r, cfg)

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

        async with self._client() as client:
            token_resp = await client.post(
                self.token_url,
                data=form,
                headers={"Accept": "application/json"},
            )
            if token_resp.status_code != 200:
                raise OAuthError(
                    f"OAuth token exchange failed with status {token_resp.status_code}."
                )
            token_data = token_resp.json()
            if not isinstance(token_data, Mapping):
                raise OAuthError("OAuth token endpoint returned a non-object payload.")
            access_token = str(token_data.get("access_token", ""))
            if not access_token:
                raise OAuthError("OAuth token response missing access_token.")

            profile = await self._fetch_userinfo(client, access_token)
            return self._parse_user(profile, token_data)

    async def _fetch_userinfo(self, client: httpx.AsyncClient, access_token: str) -> dict[str, Any]:
        resp = await client.get(
            self.userinfo_url,
            headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
        )
        if resp.status_code != 200:
            raise OAuthError(f"OAuth userinfo request failed with status {resp.status_code}.")
        payload = resp.json()
        if not isinstance(payload, dict):
            raise OAuthError("OAuth userinfo endpoint returned a non-object payload.")
        return payload

    def _parse_user(self, raw: dict[str, Any], token_data: Mapping[str, Any]) -> SocialUser:
        return SocialUser(
            id=str(raw.get("sub") or raw.get("id") or ""),
            email=raw.get("email") if isinstance(raw.get("email"), str) else None,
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
