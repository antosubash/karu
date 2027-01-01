"""Generic OpenID Connect (OIDC) provider with Discovery 1.0, JWKS, claim mapping, and logout."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx2

from karu._internal.clock import clock_timestamp
from karu._internal.fakes import resolve_http_transport
from karu._internal.json import SecretStr
from karu._internal.protocols import Clock
from karu.auth.social.oauth import (
    OAuthConfig,
    OAuthError,
    OAuthProvider,
    SocialUser,
    decode_provider_json,
    validate_oauth_url,
)
from karu.web.request import Request
from karu.web.response import Response

if TYPE_CHECKING:
    from karu.auth.social._authlib import AsyncOAuth2Client

__all__ = ["OIDCDiscovery", "OIDCProvider"]

_STANDARD_CLAIM_KEYS = frozenset(
    {"id", "sub", "email", "email_verified", "name", "avatar", "picture"}
)


@dataclass(frozen=True, slots=True)
class OIDCDiscovery:
    """Validated OpenID Connect Discovery 1.0 provider metadata."""

    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str
    userinfo_endpoint: str | None = None
    end_session_endpoint: str | None = None


def _validate_issuer(issuer: str, *, allow_http_for_testing: bool = False) -> str:
    if not isinstance(issuer, str) or not issuer.strip():
        raise ValueError("OIDC issuer must be a non-empty URL.")
    validate_oauth_url(issuer, allow_http_for_testing=allow_http_for_testing)
    parsed = urlsplit(issuer)
    if parsed.query or parsed.fragment:
        raise ValueError(f"OIDC issuer must not include a query or fragment, got {issuer!r}.")
    return issuer


def _normalize_claim_map(claim_map: Mapping[str, str] | None) -> dict[str, str]:
    if not claim_map:
        return {}
    normalized: dict[str, str] = {}
    for dest, source in claim_map.items():
        if not isinstance(dest, str) or not dest.strip():
            raise ValueError("OIDC claim_map keys must be non-empty strings.")
        if not isinstance(source, str) or not source.strip():
            raise ValueError(f"OIDC claim_map value for {dest!r} must be a non-empty string.")
        normalized[dest] = source
    if "id" in normalized and "sub" in normalized:
        raise ValueError("OIDC claim_map cannot specify both 'id' and 'sub'.")
    if "avatar" in normalized and "picture" in normalized:
        raise ValueError("OIDC claim_map cannot specify both 'avatar' and 'picture'.")
    return normalized


def _lookup_claim(data: Mapping[str, Any], path: str) -> Any:
    if path in data:
        return data[path]
    if "." not in path:
        return None
    current: Any = data
    for part in path.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return None
        current = current[part]
    return current


def _unset_claim(data: dict[str, Any], path: str) -> None:
    if path in data:
        data.pop(path, None)
        return
    if "." not in path:
        return
    parts = path.split(".")
    current: Any = data
    for part in parts[:-1]:
        if not isinstance(current, Mapping) or part not in current:
            return
        if not isinstance(current[part], Mapping):
            return
        copied = dict(current[part])
        if isinstance(current, dict):
            current[part] = copied
        current = copied
    if isinstance(current, dict):
        current.pop(parts[-1], None)


def _validate_discovered_url(
    payload: Mapping[str, Any],
    field: str,
    *,
    required: bool,
    allow_http_for_testing: bool,
) -> str | None:
    value = payload.get(field)
    if value is None:
        if required:
            raise OAuthError(
                "OIDC discovery document is missing required '{field}'.",
                values={"field": field},
            )
        return None
    if not isinstance(value, str) or not value:
        raise OAuthError(
            "OIDC discovery field '{field}' must be a non-empty URL.",
            values={"field": field},
        )
    try:
        return validate_oauth_url(value, allow_http_for_testing=allow_http_for_testing)
    except ValueError as exc:
        raise OAuthError(
            "OIDC discovery field '{field}' must use HTTPS.",
            values={"field": field},
        ) from exc


class OIDCProvider(OAuthProvider):
    """Generic OpenID Connect provider configured from an issuer URL via Discovery 1.0."""

    name: str = "oidc"
    default_scopes: tuple[str, ...] = ("openid", "email", "profile")

    def __init__(
        self,
        issuer: str,
        client_id: str | None = None,
        client_secret: str | SecretStr | None = None,
        *,
        redirect_uri: str = "",
        config: OAuthConfig | None = None,
        name: str = "oidc",
        scopes: Sequence[str] = ("openid", "email", "profile"),
        claim_map: Mapping[str, str] | None = None,
        fetch_userinfo: bool = True,
        discovery_ttl: float = 3600.0,
        pending_ttl: float = 600.0,
        transport: httpx2.AsyncBaseTransport | None = None,
        allow_http_for_testing: bool = False,
        clock: Clock | None = None,
    ) -> None:
        validated_issuer = _validate_issuer(issuer, allow_http_for_testing=allow_http_for_testing)
        if not isinstance(name, str) or not name.strip():
            raise ValueError("OIDC provider name must be a non-empty string.")
        if (
            isinstance(discovery_ttl, bool)
            or not isinstance(discovery_ttl, (int, float))
            or not math.isfinite(discovery_ttl)
            or discovery_ttl <= 0
        ):
            raise ValueError("OIDC discovery_ttl must be a positive finite number.")
        if isinstance(scopes, (str, bytes)):
            raise TypeError("OIDC scopes must be a sequence of scope names, not a bare string.")

        resolved_scopes = tuple(scopes)
        resolved_config = self._resolve_init_config(
            config=config,
            client_id=client_id,
            client_secret=client_secret,
            redirect_uri=redirect_uri,
            scopes=resolved_scopes,
            allow_http_for_testing=allow_http_for_testing,
        )
        normalized_claims = _normalize_claim_map(claim_map)

        self.name = name
        self.default_scopes = resolved_scopes
        super().__init__(
            resolved_config,
            pending_ttl=pending_ttl,
            transport=transport,
            allow_http_for_testing=allow_http_for_testing,
            clock=clock,
        )
        self._issuer = validated_issuer
        self._discovery_url = f"{validated_issuer.rstrip('/')}/.well-known/openid-configuration"
        self._discovery_ttl = float(discovery_ttl)
        self._discovery: OIDCDiscovery | None = None
        self._discovery_fetched_at = 0.0
        self._discovery_lock = asyncio.Lock()
        self._claim_map = normalized_claims
        self._fetch_userinfo_enabled = bool(fetch_userinfo)
        self.issuers = (validated_issuer,)

    @staticmethod
    def _resolve_init_config(
        *,
        config: OAuthConfig | None,
        client_id: str | None,
        client_secret: str | SecretStr | None,
        redirect_uri: str,
        scopes: tuple[str, ...],
        allow_http_for_testing: bool,
    ) -> OAuthConfig | None:
        if config is not None:
            if client_id is not None or client_secret is not None or redirect_uri:
                raise ValueError("Pass either 'config' or 'client_id'/'client_secret', not both.")
            return config
        if client_id is None and client_secret is None and not redirect_uri:
            return None
        if not client_id:
            raise ValueError("OIDCProvider requires a non-empty client_id.")
        if client_secret is None:
            raise ValueError("OIDCProvider requires client_secret when client_id is provided.")
        if redirect_uri:
            validate_oauth_url(redirect_uri, allow_http_for_testing=allow_http_for_testing)
        secret = client_secret if isinstance(client_secret, SecretStr) else SecretStr(client_secret)
        return OAuthConfig(
            client_id=client_id,
            client_secret=secret,
            redirect_uri=redirect_uri,
            scopes=scopes,
        )

    @property
    def issuer(self) -> str:
        return self._issuer

    @property
    def discovery_url(self) -> str:
        return self._discovery_url

    async def discover(self, *, force: bool = False) -> OIDCDiscovery:
        """Fetch and cache the provider's ``.well-known/openid-configuration`` document."""
        now = clock_timestamp(self._clock)
        if (
            not force
            and self._discovery is not None
            and now - self._discovery_fetched_at < self._discovery_ttl
        ):
            return self._discovery

        async with self._discovery_lock:
            now = clock_timestamp(self._clock)
            if (
                not force
                and self._discovery is not None
                and now - self._discovery_fetched_at < self._discovery_ttl
            ):
                return self._discovery
            doc = await self._fetch_discovery()
            self._discovery = doc
            self._discovery_fetched_at = now
            if force or self._keys is None or self._keys.url != doc.jwks_uri:
                self._keys = self._authlib.SigningKeys(doc.jwks_uri, max_age=self._discovery_ttl)
            return doc

    async def _fetch_discovery(self) -> OIDCDiscovery:
        try:
            async with httpx2.AsyncClient(
                follow_redirects=False,
                transport=resolve_http_transport(self._transport),
                timeout=15.0,
            ) as client:
                resp = await client.get(self._discovery_url, headers={"Accept": "application/json"})
        except httpx2.HTTPError as exc:
            raise OAuthError(
                "Could not reach the OIDC provider '{name}'.", values={"name": self.name}
            ) from exc

        if resp.status_code != 200:
            raise OAuthError(
                "OIDC discovery request failed with status {status}.",
                values={"status": resp.status_code},
            )
        payload = decode_provider_json(resp, "discovery")
        if not isinstance(payload, Mapping):
            raise OAuthError("OIDC discovery endpoint returned a non-object payload.")

        discovered_issuer = payload.get("issuer")
        if not isinstance(discovered_issuer, str) or discovered_issuer != self._issuer:
            raise OAuthError("OIDC discovery issuer mismatch.")

        auth_ep = _validate_discovered_url(
            payload,
            "authorization_endpoint",
            required=True,
            allow_http_for_testing=self._allow_http,
        )
        token_ep = _validate_discovered_url(
            payload,
            "token_endpoint",
            required=True,
            allow_http_for_testing=self._allow_http,
        )
        jwks_uri = _validate_discovered_url(
            payload,
            "jwks_uri",
            required=True,
            allow_http_for_testing=self._allow_http,
        )
        userinfo_ep = _validate_discovered_url(
            payload,
            "userinfo_endpoint",
            required=False,
            allow_http_for_testing=self._allow_http,
        )
        end_session_ep = _validate_discovered_url(
            payload,
            "end_session_endpoint",
            required=False,
            allow_http_for_testing=self._allow_http,
        )
        return OIDCDiscovery(
            issuer=discovered_issuer,
            authorization_endpoint=auth_ep or "",
            token_endpoint=token_ep or "",
            jwks_uri=jwks_uri or "",
            userinfo_endpoint=userinfo_ep,
            end_session_endpoint=end_session_ep,
        )

    async def redirect(  # ty: ignore[incompatible-method-override]
        self, request: Request, *, scopes: Sequence[str] = ()
    ) -> Response:
        """Initiate the OIDC redirect after resolving discovery metadata."""
        return await self.redirect_with(request, self._require_config(), scopes=scopes)

    async def redirect_with(  # ty: ignore[incompatible-method-override]
        self,
        request: Request,
        cfg: OAuthConfig,
        *,
        scopes: Sequence[str] = (),
    ) -> Response:
        """Initiate an OIDC redirect using dynamic ``cfg`` and discovered endpoints."""
        doc = await self.discover()
        return self._redirect_to(request, cfg, doc.authorization_endpoint, scopes=scopes)

    async def user_with(self, request: Request, cfg: OAuthConfig) -> SocialUser:
        """Verify pending login, exchange code, validate ID token, and return ``SocialUser``."""
        pending = await self._consume_pending(request, cfg)
        code = self._extract_callback_code(request)
        doc = await self.discover()

        try:
            async with self._client(cfg) as client:
                return await self._exchange_oidc(client, code, cfg, pending, doc)
        except httpx2.HTTPError as exc:
            raise OAuthError(
                "Could not reach the OIDC provider '{name}'.", values={"name": self.name}
            ) from exc

    async def _exchange_oidc(
        self,
        client: AsyncOAuth2Client,
        code: str,
        cfg: OAuthConfig,
        pending: Mapping[str, Any],
        doc: OIDCDiscovery,
    ) -> SocialUser:
        token = await self._fetch_token(client, code, cfg, pending, token_url=doc.token_endpoint)
        if token.get("id_token") is None:
            raise OAuthError("OIDC token response missing id_token.")
        claims = await self._verify_id_token(client, token, cfg, pending)

        profile: dict[str, Any] = dict(claims)
        if self._fetch_userinfo_enabled and doc.userinfo_endpoint:
            try:
                userinfo = await self._fetch_userinfo_from(client, doc.userinfo_endpoint)
            except self._authlib.OAuthError as exc:
                raise OAuthError("OAuth client can't use the access token it was given.") from exc
            if userinfo.get("sub") != claims["sub"]:
                raise OAuthError("OAuth userinfo response is about a different user.")
            profile = {**claims, **userinfo, "sub": claims["sub"]}
            email_claim = self._claim_map.get("email", "email")
            email_verified_claim = self._claim_map.get("email_verified", "email_verified")
            userinfo_email = _lookup_claim(userinfo, email_claim)
            if (
                userinfo_email is not None
                and userinfo_email != _lookup_claim(claims, email_claim)
                and _lookup_claim(userinfo, email_verified_claim) is None
            ):
                _unset_claim(profile, email_verified_claim)

        user = self._parse_user(profile, token)
        if not user.id:
            raise OAuthError("OIDC response has no user id.")
        return replace(user, claims=claims)

    def _parse_user(self, raw: dict[str, Any], token_data: Mapping[str, Any]) -> SocialUser:
        id_claim = self._claim_map.get("id") or self._claim_map.get("sub") or "sub"
        email_claim = self._claim_map.get("email", "email")
        email_verified_claim = self._claim_map.get("email_verified", "email_verified")
        name_claim = self._claim_map.get("name", "name")
        avatar_claim = self._claim_map.get("avatar") or self._claim_map.get("picture") or "picture"

        mapped_raw = dict(raw)
        for dest, source in self._claim_map.items():
            if dest in _STANDARD_CLAIM_KEYS:
                continue
            value = _lookup_claim(raw, source)
            if value is not None:
                mapped_raw[dest] = value

        return self._build_user(
            mapped_raw,
            token_data,
            id=_lookup_claim(raw, id_claim),
            email=_lookup_claim(raw, email_claim),
            email_verified=_lookup_claim(raw, email_verified_claim),
            name=_lookup_claim(raw, name_claim),
            avatar=_lookup_claim(raw, avatar_claim),
        )

    async def logout_url(
        self,
        *,
        id_token_hint: str | None = None,
        post_logout_redirect_uri: str | None = None,
        state: str | None = None,
        client_id: str | None = None,
    ) -> str:
        """Build an RP-initiated logout URL from the discovered ``end_session_endpoint``."""
        doc = await self.discover()
        if not doc.end_session_endpoint:
            raise OAuthError(
                "OIDC provider '{name}' does not advertise an end_session_endpoint.",
                values={"name": self.name},
            )
        if post_logout_redirect_uri is not None:
            validate_oauth_url(post_logout_redirect_uri, allow_http_for_testing=self._allow_http)

        resolved_client_id = (
            client_id
            if client_id is not None
            else (self._config.client_id if self._config is not None else None)
        )
        parts = urlsplit(doc.end_session_endpoint)
        params = list(parse_qsl(parts.query, keep_blank_values=True))
        if id_token_hint:
            params.append(("id_token_hint", id_token_hint))
        if resolved_client_id:
            params.append(("client_id", resolved_client_id))
        if post_logout_redirect_uri:
            params.append(("post_logout_redirect_uri", post_logout_redirect_uri))
        if state:
            params.append(("state", state))
        return urlunsplit(
            (parts.scheme, parts.netloc, parts.path, urlencode(params), parts.fragment)
        )
