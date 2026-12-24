"""Base OAuth2 provider: Authlib's client, bound to one single-use login in the session."""

from __future__ import annotations

import re
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx2

from karu._internal.clock import clock_timestamp
from karu._internal.errors import HttpError
from karu._internal.fakes import resolve_http_transport
from karu._internal.json import SecretStr
from karu._internal.protocols import Clock
from karu.auth.social._security import consume_pending_atomic
from karu.web.redirect import redirect
from karu.web.request import Request
from karu.web.response import Response

if TYPE_CHECKING:
    from karu.auth.social._authlib import AsyncOAuth2Client, SigningKeys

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
    """Normalized identity payload returned by an OAuth2 provider.

    Link accounts by provider name and ``id``. Use ``email`` for that only when
    ``email_verified`` is true, or its owner may be someone else. ``claims`` holds the
    checked id_token, empty when the provider sent none.
    """

    id: str
    email: str | None = None
    email_verified: bool | None = None
    name: str | None = None
    avatar: str | None = None
    access_token: str = field(default="", repr=False)
    refresh_token: str | None = field(default=None, repr=False)
    expires_in: int | None = None
    raw: dict[str, Any] = field(default_factory=dict)
    claims: Mapping[str, Any] = field(default_factory=dict)


def validate_oauth_url(url: str, *, allow_http_for_testing: bool = False) -> str:
    """Enforce HTTPS on OAuth2 endpoints unless allow_http_for_testing=True."""
    parsed = urlsplit(url)
    scheme = parsed.scheme.lower()
    if scheme == "https" and parsed.netloc:
        return url
    if allow_http_for_testing and scheme == "http" and parsed.netloc:
        return url
    raise ValueError(f"OAuth endpoint must use HTTPS, got {url!r}.")


def decode_provider_json(resp: httpx2.Response, endpoint: str) -> Any:
    """Decode a provider's response, which may be an HTML error page despite its status."""
    try:
        return resp.json()
    except ValueError as exc:
        raise OAuthError(f"OAuth {endpoint} endpoint returned invalid JSON.") from exc


def _error_code(value: object) -> str:
    """Return a standard code such as "access_denied"; other text could come from anyone."""
    known = isinstance(value, str) and _ERROR_CODE.fullmatch(value)
    return value if known else "unknown error"


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


class OAuthProvider:
    """Base OAuth2 authorization-code provider enforcing state/nonce/PKCE/TTL/HTTPS.

    A provider that returns an id_token also needs ``jwks_url``, where it publishes its
    signing keys, and ``issuers``, the names it signs with. ``{tenantid}`` in an issuer
    stands for the token's own tenant.
    """

    name: str = "oauth"
    authorize_url: str = ""
    token_url: str = ""
    userinfo_url: str = ""
    jwks_url: str = ""
    issuers: tuple[str, ...] = ()
    default_scopes: tuple[str, ...] = ()
    use_pkce: bool = True

    def __init__(
        self,
        config: OAuthConfig | None = None,
        *,
        pending_ttl: float = 600.0,
        transport: httpx2.AsyncBaseTransport | None = None,
        allow_http_for_testing: bool = False,
        clock: Clock | None = None,
    ) -> None:
        try:
            from karu.auth.social._authlib import SigningKeys
        except ImportError as exc:
            raise ImportError(
                "Social login requires the optional 'social' extra: pip install 'karu[social]'."
            ) from exc

        if bool(self.jwks_url) != bool(self.issuers):
            raise ValueError(f"OAuth provider {self.name!r} needs both jwks_url and issuers.")
        self._config = config
        self._pending_ttl = max(30.0, float(pending_ttl))
        self._transport = transport
        self._allow_http = bool(allow_http_for_testing)
        self._clock = clock
        self._keys: SigningKeys | None = SigningKeys(self.jwks_url) if self.jwks_url else None
        for ep in (self.authorize_url, self.token_url, self.userinfo_url, self.jwks_url):
            if ep:
                validate_oauth_url(ep, allow_http_for_testing=self._allow_http)

    def _require_config(self) -> OAuthConfig:
        if self._config is None:
            raise OAuthError(f"OAuth provider {self.name!r} has no default OAuthConfig.")
        return self._config

    def _client(self, cfg: OAuthConfig) -> AsyncOAuth2Client:
        from karu.auth.social._authlib import AsyncOAuth2Client

        return AsyncOAuth2Client(
            cfg.client_id,
            cfg.client_secret.get_secret_value(),
            token_endpoint_auth_method="client_secret_post",  # noqa: S106
            leeway=0,
            follow_redirects=False,
            transport=resolve_http_transport(self._transport),
            timeout=15.0,
        )

    def redirect(self, request: Request, *, scopes: Sequence[str] = ()) -> Response:
        """Initiate the OAuth2 redirect using this provider's default config."""
        return self.redirect_with(request, self._require_config(), scopes=scopes)

    def redirect_with(
        self,
        request: Request,
        cfg: OAuthConfig,
        *,
        scopes: Sequence[str] = (),
    ) -> Response:
        """Initiate OAuth2 redirect using dynamic cfg and bind pendingLogin in session."""
        from karu.auth.social._authlib import authorization_url

        sess = request.session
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

        location = authorization_url(
            self.authorize_url,
            client_id=cfg.client_id,
            redirect_uri=cfg.redirect_uri,
            scopes=tuple(scopes) or cfg.scopes or self.default_scopes,
            state=state,
            nonce=nonce,
            code_verifier=pkce_verifier if self.use_pkce else None,
        )
        return redirect(location, status=302)

    async def _consume_pending(self, request: Request, cfg: OAuthConfig) -> dict[str, Any]:
        return await consume_pending_atomic(
            request,
            PENDING_LOGIN_SESSION_KEY,
            self.name,
            cfg.client_id,
            clock_timestamp(self._clock),
            OAuthError,
        )

    async def user(self, request: Request) -> SocialUser:
        """Complete the OAuth2 callback using this provider's default config."""
        return await self.user_with(request, self._require_config())

    async def user_with(self, request: Request, cfg: OAuthConfig) -> SocialUser:
        """Verify and pop pendingLogin, exchange code with PKCE, and fetch SocialUser."""
        validate_oauth_url(self.token_url, allow_http_for_testing=self._allow_http)
        validate_oauth_url(self.userinfo_url, allow_http_for_testing=self._allow_http)
        pending = await self._consume_pending(request, cfg)

        denied = request.query_params.get("error", "")
        if denied:
            # Such as "access_denied" when the person presses Cancel.
            raise OAuthError(f"The OAuth provider refused the login: {_error_code(denied)}.")
        code = request.query_params.get("code", "")
        if not code:
            raise OAuthError("Missing OAuth authorization code.")

        try:
            async with self._client(cfg) as client:
                return await self._exchange(client, code, cfg, pending)
        except httpx2.HTTPError as exc:
            raise OAuthError(f"Could not reach the OAuth provider {self.name!r}.") from exc

    async def _exchange(
        self, client: AsyncOAuth2Client, code: str, cfg: OAuthConfig, pending: Mapping[str, Any]
    ) -> SocialUser:
        """Trade the authorization code for a token and fetch the user it belongs to."""
        from karu.auth.social import _authlib

        token = await self._fetch_token(client, code, cfg, pending)
        claims = None
        if token.get("id_token") is not None:
            claims = await self._verify_id_token(client, token, cfg, pending)

        try:
            profile = await self._fetch_userinfo(client)
        except _authlib.OAuthError as exc:
            # Such as one that has expired already, or isn't a bearer token.
            raise OAuthError("OAuth client can't use the access token it was given.") from exc
        if claims is not None and profile.get("sub", claims["sub"]) != claims["sub"]:
            raise OAuthError("OAuth userinfo response is about a different user.")
        user = self._parse_user(profile, token)
        if not user.id:
            # Apps look accounts up by this id, so an empty one could match the wrong person.
            raise OAuthError("OAuth userinfo response has no user id.")
        return replace(user, claims=claims) if claims is not None else user

    async def _fetch_token(
        self, client: AsyncOAuth2Client, code: str, cfg: OAuthConfig, pending: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        from karu.auth.social import _authlib

        params: dict[str, Any] = {}
        if self.use_pkce:
            params["code_verifier"] = str(pending.get("pkce_verifier", ""))
        try:
            token = await client.fetch_token(
                self.token_url,
                grant_type="authorization_code",
                code=code,
                redirect_uri=cfg.redirect_uri,
                **params,
            )
        except _authlib.OAuthError as exc:
            raise OAuthError(f"OAuth token exchange failed: {_error_code(exc.error)}.") from exc
        except httpx2.HTTPStatusError as exc:
            status = exc.response.status_code
            raise OAuthError(f"OAuth token exchange failed with status {status}.") from exc
        except (TypeError, ValueError) as exc:
            raise OAuthError("OAuth token endpoint returned an invalid token.") from exc
        if not token.get("access_token"):
            raise OAuthError("OAuth token response missing access_token.")
        return token

    async def _verify_id_token(
        self,
        client: AsyncOAuth2Client,
        token: Mapping[str, Any],
        cfg: OAuthConfig,
        pending: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        """Return the id_token's claims once its signature, issuer, audience and nonce hold."""
        from karu.auth.social import _authlib

        if self._keys is None:
            raise OAuthError(
                f"OAuth provider {self.name!r} returned an id_token: set its jwks_url and issuers."
            )
        nonce = pending.get("nonce")
        if not nonce:
            raise OAuthError("Missing expected OAuth nonce for id_token verification.")
        try:
            decoded = await self._keys.decode(client, token["id_token"])
            return _authlib.check_claims(
                decoded,
                issuers=self.issuers,
                client_id=cfg.client_id,
                nonce=nonce,
                access_token=token["access_token"],
                now=clock_timestamp(self._clock),
            )
        except _authlib.JoseError as exc:
            raise OAuthError(f"OAuth id_token is not valid: {exc.error}.") from exc
        except httpx2.HTTPStatusError as exc:
            status = exc.response.status_code
            raise OAuthError(f"OAuth signing keys request failed with status {status}.") from exc
        except (KeyError, TypeError, ValueError) as exc:
            raise OAuthError("OAuth id_token or signing keys could not be read.") from exc

    async def _fetch_userinfo(self, client: AsyncOAuth2Client) -> dict[str, Any]:
        """Fetch the profile; the client adds the access token to its requests."""
        resp = await client.get(self.userinfo_url, headers={"Accept": "application/json"})
        if resp.status_code != 200:
            raise OAuthError(f"OAuth userinfo request failed with status {resp.status_code}.")
        payload = decode_provider_json(resp, "userinfo")
        if not isinstance(payload, dict):
            raise OAuthError("OAuth userinfo endpoint returned a non-object payload.")
        return payload

    def _parse_user(self, raw: dict[str, Any], token_data: Mapping[str, Any]) -> SocialUser:
        verified = raw.get("email_verified")
        return self._build_user(
            raw,
            token_data,
            id=raw.get("sub") or raw.get("id"),
            email=raw.get("email"),
            email_verified=verified if isinstance(verified, bool) else None,
            name=raw.get("name"),
            avatar=raw.get("picture"),
        )

    @staticmethod
    def _build_user(
        raw: dict[str, Any],
        token_data: Mapping[str, Any],
        *,
        id: Any,
        email: Any = None,
        email_verified: bool | None = None,
        name: Any = None,
        avatar: Any = None,
    ) -> SocialUser:
        """Build the user from a provider's fields, dropping any that isn't text."""
        expires_in = token_data.get("expires_in")
        return SocialUser(
            id=str(id or ""),
            email=_text(email),
            email_verified=email_verified,
            name=_text(name),
            avatar=_text(avatar),
            access_token=str(token_data.get("access_token", "")),
            refresh_token=_text(token_data.get("refresh_token")),
            expires_in=expires_in if isinstance(expires_in, int) else None,
            raw=raw,
        )
