"""The parts of a social login that Authlib and joserfc do; import only with ``karu[social]``."""

from __future__ import annotations

import contextlib
from collections.abc import Mapping, Sequence
from typing import Any

import httpx2
from authlib.integrations.httpx_client import AsyncOAuth2Client, OAuthError
from authlib.oauth2 import OAuth2Client
from authlib.oidc.core import CodeIDToken
from cryptography.exceptions import UnsupportedAlgorithm
from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import JWKRegistry, Key
from joserfc.jws import JWSRegistry

__all__ = [
    "AsyncOAuth2Client",
    "JoseError",
    "OAuthError",
    "SigningKeys",
    "authorization_url",
    "check_claims",
]

# Signed with the provider's private key only. HS256 would accept its public key as a secret.
_ALGORITHMS = ["RS256", "ES256"]
_CLOCK_SKEW = 120
_KEYS_MAX_AGE = 3600


def authorization_url(
    url: str,
    *,
    client_id: str,
    redirect_uri: str,
    scopes: Sequence[str],
    state: str,
    nonce: str,
    code_verifier: str | None,
) -> str:
    """Return the address on the provider's site where the person logs in."""
    client = OAuth2Client(
        None,
        client_id=client_id,
        redirect_uri=redirect_uri,
        scope=" ".join(scopes) or None,
        code_challenge_method="S256" if code_verifier else None,
    )
    return client.create_authorization_url(
        url, state=state, code_verifier=code_verifier, nonce=nonce
    )[0]


class SigningKeys:
    """The keys a provider signs id_tokens with, kept for max_age or until none of them fits."""

    def __init__(self, url: str, *, max_age: float = _KEYS_MAX_AGE) -> None:
        self._url = url
        self._max_age = float(max_age)
        self._keys: list[Key] = []
        self._fetched_at = 0.0

    @property
    def url(self) -> str:
        return self._url

    async def decode(self, client: httpx2.AsyncClient, id_token: str, now: float) -> jwt.Token:
        """Return the token if one of the provider's keys signed it."""
        # The age limit drops a key that the provider has withdrawn.
        if self._keys and now - self._fetched_at < self._max_age:
            # Providers replace their keys every few weeks, not all under a new id.
            with contextlib.suppress(JoseError):
                return self._decode(id_token)
        self._keys, self._fetched_at = await self._fetch(client), now
        return self._decode(id_token)

    def _decode(self, id_token: str) -> jwt.Token:
        # Not every provider gives its keys an id, or a different one each, so try them all.
        registry = JWSRegistry(algorithms=_ALGORITHMS, strict_check_header=False)
        *others, last = self._keys
        for key in others:
            with contextlib.suppress(JoseError):
                return jwt.decode(id_token, key, registry=registry)
        return jwt.decode(id_token, last, registry=registry)

    async def _fetch(self, client: httpx2.AsyncClient) -> list[Key]:
        # These are public, so the person's access token stays out of the request.
        resp = await client.get(self._url, auth=None)
        resp.raise_for_status()
        # A provider can add a key that can't be read here; the others must keep working.
        readable: list[Key] = []
        for key in resp.json()["keys"]:
            with contextlib.suppress(
                JoseError, KeyError, TypeError, ValueError, UnsupportedAlgorithm
            ):
                readable.append(JWKRegistry.import_key(key))
        if not readable:
            raise ValueError("The provider has no signing key that can be read.")
        return readable


def check_claims(
    token: jwt.Token,
    *,
    issuers: Sequence[str],
    client_id: str,
    nonce: str,
    access_token: str,
    now: float,
) -> dict[str, Any]:
    """Return the claims if the provider made the token for this app and this login."""

    def _known_issuer(claims: Mapping[str, Any], issuer: Any) -> bool:
        tenant = str(claims.get("tid", ""))
        return issuer in [known.replace("{tenantid}", tenant) for known in issuers]

    claims = CodeIDToken(
        token.claims,
        token.header,
        {"iss": {"validate": _known_issuer}},
        {"client_id": client_id, "nonce": nonce, "access_token": access_token},
    )
    claims.validate(now=int(now), leeway=_CLOCK_SKEW)
    return dict(claims)
